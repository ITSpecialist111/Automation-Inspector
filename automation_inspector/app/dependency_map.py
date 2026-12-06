"""Build the Automation Inspector API model from a Home Assistant snapshot."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from app import APP_VERSION
from app.automation_file import FileAutomation, scan_automations_file
from app.compatibility import inspect_compatibility
from app.ha_client import HomeAssistantClient, SourceSnapshot
from app.references import (
    ENTITY_ID_RE,
    ENTITY_MATCH_ALL,
    ENTITY_REGISTRY_ID_RE,
    TargetUse,
    collect_entity_references,
    iter_target_uses,
)
from app.settings import Settings

LOG = logging.getLogger(__name__)

HELPER_DOMAINS = {
    "counter",
    "input_boolean",
    "input_button",
    "input_datetime",
    "input_number",
    "input_select",
    "input_text",
    "schedule",
    "timer",
}


def _as_set(value: Any) -> set[str]:
    if isinstance(value, str):
        return {value}
    if isinstance(value, (list, tuple, set)):
        return {item for item in value if isinstance(item, str)}
    return set()


def _description_for(snapshot: SourceSnapshot, use: TargetUse) -> dict[str, Any] | None:
    if not use.component:
        return None
    if use.kind == "trigger":
        value = snapshot.trigger_descriptions.get(use.component)
        return value if isinstance(value, dict) else None
    if use.kind == "condition":
        value = snapshot.condition_descriptions.get(use.component)
        return value if isinstance(value, dict) else None
    if use.kind == "action" and "." in use.component:
        domain, service = use.component.split(".", 1)
        services = snapshot.service_descriptions.get(domain)
        if isinstance(services, dict):
            value = services.get(service)
            return value if isinstance(value, dict) else None
    return None


def _entity_filters(target_description: Mapping[str, Any]) -> list[dict[str, Any]]:
    filters = target_description.get("entity", [])
    if isinstance(filters, dict):
        return [filters]
    if isinstance(filters, list):
        return [item for item in filters if isinstance(item, dict)]
    return []


def _matches_target(
    *,
    entity_id: str,
    direct: bool,
    use: TargetUse,
    snapshot: SourceSnapshot,
    state_map: Mapping[str, dict[str, Any]],
    registry_map: Mapping[str, dict[str, Any]],
) -> bool:
    description = _description_for(snapshot, use)
    if description is None:
        if direct:
            return True
        component_domain = (use.component or "").split(".", 1)[0]
        entity_domain = entity_id.split(".", 1)[0]
        source_domain = str(snapshot.entity_sources.get(entity_id, {}).get("domain", ""))
        return component_domain in {entity_domain, source_domain} or not component_domain

    target_description = description.get("target")
    if not isinstance(target_description, dict):
        return direct
    entry = registry_map.get(entity_id, {})
    if (
        not direct
        and target_description.get("primary_entities_only", True)
        and entry.get("entity_category") is not None
    ):
        return False

    filters = _entity_filters(target_description)
    if not filters:
        return True
    state = state_map.get(entity_id, {})
    raw_attributes = state.get("attributes")
    attributes: dict[str, Any] = raw_attributes if isinstance(raw_attributes, dict) else {}
    entity_domain = entity_id.split(".", 1)[0]
    integration = str(snapshot.entity_sources.get(entity_id, {}).get("domain", ""))
    device_class = (
        attributes.get("device_class")
        or entry.get("device_class")
        or entry.get("original_device_class")
    )
    supported_features = attributes.get("supported_features", 0)
    try:
        supported = int(supported_features or 0)
    except (TypeError, ValueError):
        supported = 0

    for entity_filter in filters:
        filter_integration = entity_filter.get("integration")
        if filter_integration and integration != filter_integration:
            continue
        domains = _as_set(entity_filter.get("domain"))
        if domains and entity_domain not in domains:
            continue
        device_classes = _as_set(entity_filter.get("device_class"))
        if device_classes and device_class not in device_classes:
            continue
        features = entity_filter.get("supported_features", [])
        if isinstance(features, int):
            features = [features]
        if (
            isinstance(features, list)
            and features
            and not any(
                isinstance(feature, int) and feature & supported == feature for feature in features
            )
        ):
            continue
        return True
    return False


def _validation_findings(validation: Mapping[str, Any], source_key: str) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for section, result in validation.items():
        if not isinstance(result, dict) or result.get("valid") is not False:
            continue
        findings.append(
            {
                "code": f"invalid_{section}",
                "severity": "error",
                "path": f"$.{section}",
                "message": str(result.get("error") or f"Invalid {section}"),
                "current": None,
                "replacement": None,
                "docs_url": "https://www.home-assistant.io/docs/automation/",
                "source": source_key,
            }
        )
    return findings


def _target_findings(targets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    labels = {
        "missing_devices": "device",
        "missing_areas": "area",
        "missing_floors": "floor",
        "missing_labels": "label",
    }
    excluded_labels = {
        "missing_excluded_devices": "device",
        "missing_excluded_areas": "area",
        "missing_excluded_floors": "floor",
        "missing_excluded_labels": "label",
    }
    for target in targets:
        for field, label in labels.items():
            for missing in target.get(field, []):
                findings.append(
                    {
                        "code": "missing_target",
                        "severity": "error",
                        "path": target["path"],
                        "message": f"Referenced {label} target '{missing}' does not exist.",
                        "current": missing,
                        "replacement": None,
                        "docs_url": "https://www.home-assistant.io/docs/automation/",
                    }
                )
        for field, label in excluded_labels.items():
            for missing in target.get(field, []):
                findings.append(
                    {
                        "code": "missing_excluded_target",
                        "severity": "warning",
                        "path": f"{target['path']}.exclude",
                        "message": f"Excluded {label} target '{missing}' does not exist.",
                        "current": missing,
                        "replacement": None,
                        "docs_url": "https://www.home-assistant.io/docs/automation/targets/#excluding-targets",
                    }
                )
    return findings


def _latest_traces(traces: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    latest: dict[str, dict[str, Any]] = {}
    for trace in traces:
        if trace.get("not_triggered"):
            continue
        domain = str(trace.get("domain") or "automation")
        item_id = trace.get("item_id")
        timestamp = trace.get("timestamp")
        if not isinstance(item_id, str) or not isinstance(timestamp, dict):
            continue
        key = f"{domain}:{item_id}"
        start = str(timestamp.get("start", ""))
        previous = latest.get(key)
        previous_start = str((previous or {}).get("timestamp", {}).get("start", ""))
        if previous is None or start > previous_start:
            latest[key] = trace
    return latest


def _not_triggered_counts(traces: Iterable[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for trace in traces:
        if not trace.get("not_triggered"):
            continue
        domain = str(trace.get("domain") or "automation")
        item_id = trace.get("item_id")
        if isinstance(item_id, str):
            key = f"{domain}:{item_id}"
            counts[key] = counts.get(key, 0) + 1
    return counts


def _trace_info(
    domain: str,
    config_id: str | None,
    latest: Mapping[str, dict[str, Any]],
    details: Mapping[str, dict[str, Any]],
) -> dict[str, Any] | None:
    trace_key = f"{domain}:{config_id}" if config_id else None
    if not trace_key or trace_key not in latest:
        return None
    summary = latest[trace_key]
    template_errors: list[str] = []
    child_runs: dict[tuple[str, str, str], dict[str, str]] = {}
    detail = details.get(trace_key)
    if isinstance(detail, dict):
        steps = detail.get("trace")
        if isinstance(steps, dict):
            for elements in steps.values():
                if not isinstance(elements, list):
                    continue
                for element in elements:
                    if not isinstance(element, dict):
                        continue
                    errors = element.get("template_errors")
                    if isinstance(errors, list):
                        template_errors.extend(str(error) for error in errors)
                    child_id = element.get("child_id")
                    if isinstance(child_id, dict):
                        child_domain = child_id.get("domain")
                        child_item = child_id.get("item_id")
                        child_run = child_id.get("run_id")
                        if (
                            isinstance(child_domain, str)
                            and isinstance(child_item, str)
                            and isinstance(child_run, str)
                        ):
                            child_runs[(child_domain, child_item, child_run)] = {
                                "domain": child_domain,
                                "item_id": child_item,
                                "run_id": child_run,
                            }
    return {
        "run_id": summary.get("run_id"),
        "state": summary.get("state"),
        "script_execution": summary.get("script_execution"),
        "error": summary.get("error"),
        "timestamp": summary.get("timestamp"),
        "template_errors": sorted(set(template_errors)),
        "child_runs": list(child_runs.values()) if isinstance(detail, dict) else None,
    }


def _dedupe_findings(findings: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    unique: dict[tuple[Any, ...], dict[str, Any]] = {}
    for finding in findings:
        key = (
            finding.get("code"),
            finding.get("path"),
            finding.get("current"),
            finding.get("message"),
        )
        unique[key] = finding
    severity_order = {"error": 0, "warning": 1, "info": 2}
    return sorted(
        unique.values(),
        key=lambda item: (
            severity_order.get(str(item.get("severity")), 9),
            str(item.get("path", "")),
            str(item.get("code", "")),
        ),
    )


def _entity_status(
    entity_id: str,
    state_map: Mapping[str, dict[str, Any]],
    registry_map: Mapping[str, dict[str, Any]],
) -> tuple[str, str]:
    state = state_map.get(entity_id)
    if state is not None:
        value = str(state.get("state", "unknown"))
        return value, value if value in {"unavailable", "unknown"} else "ok"
    entry = registry_map.get(entity_id)
    if entry and entry.get("disabled_by") is not None:
        return "disabled", "disabled"
    return "missing", "missing"


def _display_name(
    attributes: Mapping[str, Any],
    registry: Mapping[str, Any],
    device_map: Mapping[str, dict[str, Any]],
    fallback: str,
) -> str:
    friendly = attributes.get("friendly_name")
    if isinstance(friendly, str) and friendly.strip():
        return friendly
    user_name = registry.get("name")
    if (
        isinstance(user_name, str)
        and user_name.strip()
        and registry.get("has_entity_name") is False
    ):
        return user_name.strip()
    entity_name_raw = user_name or registry.get("original_name")
    entity_name = entity_name_raw.strip() if isinstance(entity_name_raw, str) else ""
    if registry.get("has_entity_name") is False:
        return entity_name or fallback
    device_id = registry.get("device_id")
    device = device_map.get(str(device_id)) if isinstance(device_id, str) else None
    device_name_raw = (device.get("name_by_user") or device.get("name")) if device else None
    device_name = device_name_raw.strip() if isinstance(device_name_raw, str) else ""
    if device_name and entity_name:
        if entity_name.lower().startswith(device_name.lower()):
            return entity_name
        return f"{device_name} {entity_name}"
    if device_name and "name" in registry and registry.get("name") is None and not entity_name:
        return device_name
    return entity_name or fallback


def _target_rows(
    configs: list[tuple[str, dict[str, Any]]],
    snapshot: SourceSnapshot,
    references: dict[str, set[str]],
    state_map: Mapping[str, dict[str, Any]],
    registry_map: Mapping[str, dict[str, Any]],
    registry_ids: Mapping[str, str],
) -> list[dict[str, Any]]:
    targets: list[dict[str, Any]] = []
    for source_key, config in configs:
        for use in iter_target_uses(config):
            resolution = snapshot.target_resolutions.get(use.key, {})
            exclude_resolution = (
                snapshot.exclude_resolutions.get(use.exclude_key, {}) if use.exclude_target else {}
            )
            direct_entities = set(use.target.get("entity_id", []))
            # Unknown registry IDs stay visible as missing references because Home
            # Assistant rejects them.
            direct_entities.update(
                registry_ids.get(registry_id, registry_id)
                for registry_id in use.entity_registry_ids
            )
            excluded_direct = set(use.exclude_target.get("entity_id", []))
            excluded_direct.update(
                registry_ids.get(registry_id, registry_id)
                for registry_id in use.exclude_entity_registry_ids
            )
            excluded_entities = sorted(
                _as_set(exclude_resolution.get("referenced_entities")) | excluded_direct
            )
            excluded_set = set(excluded_entities)
            resolved_entities = _as_set(resolution.get("referenced_entities"))
            primary_entities = _as_set(resolution.get("primary_entities"))
            description = _description_for(snapshot, use)
            target_description = description.get("target") if description else None
            primary_only = isinstance(target_description, dict) and target_description.get(
                "primary_entities_only", True
            )
            matched_entities: list[str] = []
            if use.exclude_entity_match != ENTITY_MATCH_ALL:
                for entity_id in sorted((resolved_entities | direct_entities) - excluded_set):
                    direct = entity_id in direct_entities
                    if (
                        not direct
                        and primary_only
                        and "primary_entities" in resolution
                        and entity_id not in primary_entities
                    ):
                        continue
                    if direct or _matches_target(
                        entity_id=entity_id,
                        direct=False,
                        use=use,
                        snapshot=snapshot,
                        state_map=state_map,
                        registry_map=registry_map,
                    ):
                        sources = references.setdefault(entity_id, set())
                        sources.add(f"{use.kind}_target")
                        if direct and entity_id in set(use.target.get("entity_id", [])):
                            sources.add("explicit")
                        matched_entities.append(entity_id)
            targets.append(
                {
                    "path": use.path,
                    "kind": use.kind,
                    "component": use.component,
                    "entity_ids": matched_entities,
                    "device_ids": use.target.get("device_id", []),
                    "area_ids": use.target.get("area_id", []),
                    "floor_ids": use.target.get("floor_id", []),
                    "label_ids": use.target.get("label_id", []),
                    "entity_match": use.entity_match,
                    "dynamic_target": use.dynamic_target,
                    "runtime_resolved": bool(use.dynamic_target or use.exclude_dynamic_target),
                    "excluded_entity_ids": excluded_entities,
                    "excluded_device_ids": use.exclude_target.get("device_id", []),
                    "excluded_area_ids": use.exclude_target.get("area_id", []),
                    "excluded_floor_ids": use.exclude_target.get("floor_id", []),
                    "excluded_label_ids": use.exclude_target.get("label_id", []),
                    "excluded_entity_match": use.exclude_entity_match,
                    "dynamic_exclude_target": use.exclude_dynamic_target,
                    "missing_devices": sorted(_as_set(resolution.get("missing_devices"))),
                    "missing_areas": sorted(_as_set(resolution.get("missing_areas"))),
                    "missing_floors": sorted(_as_set(resolution.get("missing_floors"))),
                    "missing_labels": sorted(_as_set(resolution.get("missing_labels"))),
                    "missing_excluded_devices": sorted(
                        _as_set(exclude_resolution.get("missing_devices"))
                    ),
                    "missing_excluded_areas": sorted(
                        _as_set(exclude_resolution.get("missing_areas"))
                    ),
                    "missing_excluded_floors": sorted(
                        _as_set(exclude_resolution.get("missing_floors"))
                    ),
                    "missing_excluded_labels": sorted(
                        _as_set(exclude_resolution.get("missing_labels"))
                    ),
                    "source": source_key,
                }
            )
    return targets


def _resolve_path(config: Any, dotted_path: str) -> Any:
    current = config
    if not dotted_path.startswith("$"):
        return None
    remainder = dotted_path[1:]
    while remainder:
        if remainder.startswith("."):
            remainder = remainder[1:]
            end = len(remainder)
            for idx, ch in enumerate(remainder):
                if ch in ".[":
                    end = idx
                    break
            key = remainder[:end]
            remainder = remainder[end:]
            if not isinstance(current, dict) or key not in current:
                return None
            current = current[key]
        elif remainder.startswith("["):
            close = remainder.find("]")
            if close == -1:
                return None
            try:
                index = int(remainder[1:close])
            except ValueError:
                return None
            remainder = remainder[close + 1 :]
            if not isinstance(current, list) or not (0 <= index < len(current)):
                return None
            current = current[index]
        else:
            return None
    return current


def _entity_supports_button_step(
    entity_id: str,
    component: str,
    press_count: int,
    state_map: Mapping[str, dict[str, Any]],
) -> bool:
    domain = entity_id.split(".", 1)[0]
    state = state_map.get(entity_id, {})
    attrs = state.get("attributes", {})
    event_types = attrs.get("event_types") if isinstance(attrs, dict) else None
    if component == "button.pressed" and press_count <= 1:
        if domain in {"button", "input_button"}:
            return True
        if domain != "event":
            return False
        if isinstance(attrs, dict) and attrs.get("device_class") not in (None, "button"):
            return False
        if not isinstance(event_types, list) or not event_types:
            return True
        declared_single = {str(item) for item in event_types}
        return bool(declared_single & {"single_press", "press_end", "press_start"})
    if domain != "event":
        return False
    if isinstance(attrs, dict) and attrs.get("device_class") not in (None, "button"):
        return False
    if not isinstance(event_types, list) or not event_types:
        return True
    declared = {str(item) for item in event_types}
    if component == "button.pressed":
        return "multi_press" in declared
    if component == "button.held":
        return bool(declared & {"long_press_start", "long_press_end"})
    if component in {"button.hold_ended", "button.is_being_held"}:
        return {"long_press_start", "long_press_end"} <= declared
    return True


def _button_capability_findings(
    configs: list[tuple[str, dict[str, Any]]],
    targets: list[dict[str, Any]],
    state_map: Mapping[str, dict[str, Any]],
    registry_map: Mapping[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    config_by_source = dict(configs)
    findings: list[dict[str, Any]] = []
    button_components = {
        "button.pressed",
        "button.held",
        "button.hold_ended",
        "button.is_being_held",
    }
    for target in targets:
        component = target.get("component")
        if component not in button_components:
            continue
        if target.get("dynamic_target") or target.get("entity_match") == ENTITY_MATCH_ALL:
            continue
        entity_ids: list[str] = target.get("entity_ids", [])
        if not entity_ids:
            continue
        if not all(eid in state_map or eid in registry_map for eid in entity_ids):
            continue
        owner_path = str(target["path"]).removesuffix(".target")
        owner = _resolve_path(config_by_source.get(str(target.get("source")), {}), owner_path)
        options = owner.get("options") if isinstance(owner, dict) else None
        raw_press_count = options.get("press_count", 1) if isinstance(options, dict) else 1
        try:
            press_count = int(raw_press_count)
        except (TypeError, ValueError):
            press_count = 1
        if any(
            _entity_supports_button_step(eid, str(component), press_count, state_map)
            for eid in entity_ids
        ):
            continue
        if component == "button.pressed" and press_count <= 1:
            detail = "'button.pressed' requires a 'button', 'input_button', or 'event' entity"
        elif component == "button.pressed":
            detail = (
                f"multi-press (press_count={press_count}) requires an 'event' button entity "
                "declaring 'multi_press'"
            )
        else:
            detail = (
                f"'{component}' requires an 'event' button entity declaring hold events "
                "('button.*' and 'input_button.*' entities only emit stateless single presses)"
            )
        findings.append(
            {
                "code": "incompatible_button_target",
                "severity": "warning",
                "path": str(target["path"]),
                "message": (
                    f"Targeted entities ({', '.join(entity_ids)}) cannot satisfy {detail}."
                ),
                "current": ", ".join(entity_ids),
                "replacement": None,
                "docs_url": "https://www.home-assistant.io/blog/2026/12/02/release-202612/",
            }
        )
    return findings


def _repair_findings(
    domain: str,
    entity_id: str | None,
    config_id: str | None,
    repair_issues: Iterable[dict[str, Any]],
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    if not entity_id and not config_id:
        return findings
    for issue in repair_issues:
        if issue.get("ignored") is True:
            continue
        issue_domain = str(issue.get("domain") or "")
        issue_id = str(issue.get("issue_id") or "")
        placeholders = issue.get("translation_placeholders")
        placeholder_entities: set[str] = set()
        if isinstance(placeholders, dict):
            for value in placeholders.values():
                if isinstance(value, str):
                    lowered = value.strip().lower()
                    if ENTITY_ID_RE.fullmatch(lowered):
                        placeholder_entities.add(lowered)
                    else:
                        placeholder_entities.update(ENTITY_ID_RE.findall(lowered))
        if placeholder_entities:
            matched = bool(entity_id and entity_id.lower() in placeholder_entities)
        elif issue_domain == domain and issue_id:
            lowered_id = issue_id.lower()
            matched = False
            if entity_id:
                ent_lower = entity_id.lower()
                matched = lowered_id == ent_lower or lowered_id.startswith(f"{ent_lower}_")
            if not matched and config_id and len(config_id) >= 4:
                cfg_lower = config_id.lower()
                matched = lowered_id == cfg_lower or lowered_id == f"{domain}.{cfg_lower}"
        else:
            matched = False
        if not matched:
            continue
        severity_raw = str(issue.get("severity") or "warning").lower()
        severity = "error" if severity_raw in {"error", "critical"} else "warning"
        breaks_in = issue.get("breaks_in_ha_version")
        label = str(issue.get("translation_key") or issue_id or "repair_issue").replace("_", " ")
        suffix = f" (breaks in Home Assistant {breaks_in})" if breaks_in else ""
        learn_more = issue.get("learn_more_url")
        findings.append(
            {
                "code": "ha_repair_issue",
                "severity": severity,
                "path": "$",
                "message": f"Active Home Assistant Repair ({issue_domain}): {label}{suffix}.",
                "current": issue_id or None,
                "replacement": None,
                "docs_url": learn_more if isinstance(learn_more, str) else None,
            }
        )
    return findings


def _entity_row(
    entity_id: str,
    sources: set[str],
    snapshot: SourceSnapshot,
    state_map: Mapping[str, dict[str, Any]],
    registry_map: Mapping[str, dict[str, Any]],
    device_map: Mapping[str, dict[str, Any]],
) -> dict[str, Any]:
    entity_state = state_map.get(entity_id, {})
    entity_attributes = entity_state.get("attributes", {})
    if not isinstance(entity_attributes, dict):
        entity_attributes = {}
    registry = registry_map.get(entity_id, {})
    value, status = _entity_status(entity_id, state_map, registry_map)
    entity_domain, separator, object_id = entity_id.partition(".")
    services = snapshot.service_descriptions.get(entity_domain) if separator else None
    is_service = (
        isinstance(services, dict)
        and object_id in services
        and entity_id not in state_map
        and entity_id not in registry_map
        and sources <= {"configuration", "template_value"}
    )
    if is_service:
        value, status = "available", "ok"
    fallback_name = (
        "Unknown entity registry ID" if ENTITY_REGISTRY_ID_RE.fullmatch(entity_id) else entity_id
    )
    return {
        "id": entity_id,
        "domain": entity_domain if separator else None,
        "kind": "service" if is_service else "entity",
        "name": _display_name(entity_attributes, registry, device_map, fallback_name),
        "state": value,
        "status": status,
        "ok": status == "ok",
        "sources": sorted(sources),
        "device_id": registry.get("device_id"),
        "area_id": registry.get("area_id"),
    }


def _keep_only_templates_in_targets(value: Any, in_target: bool = False) -> Any:
    if isinstance(value, list):
        items = [_keep_only_templates_in_targets(item, in_target) for item in value]
        return [item for item in items if item is not None]
    if isinstance(value, dict):
        return {
            k: _keep_only_templates_in_targets(v, in_target or str(k) == "target")
            for k, v in value.items()
        }
    if in_target and isinstance(value, str):
        return value if any(marker in value for marker in ("{{", "{%", "{#")) else None
    return value


def _dependency_analysis(
    configs: list[tuple[str, dict[str, Any]]],
    snapshot: SourceSnapshot,
    state_map: Mapping[str, dict[str, Any]],
    registry_map: Mapping[str, dict[str, Any]],
    registry_ids: Mapping[str, str],
    device_map: Mapping[str, dict[str, Any]],
    known_domains: set[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Return one item's entity dependencies, target rows, and findings."""
    references: dict[str, set[str]] = {}
    non_target_refs: dict[str, set[str]] = {}
    compatibility: list[dict[str, Any]] = []
    for source_key, config in configs:
        for entity_id, sources in collect_entity_references(config, known_domains).items():
            references.setdefault(entity_id, set()).update(sources)
        for entity_id, sources in collect_entity_references(
            _keep_only_templates_in_targets(config), known_domains
        ).items():
            non_target_refs.setdefault(entity_id, set()).update(sources)
        compatibility.extend(inspect_compatibility(config))
        compatibility.extend(
            _validation_findings(snapshot.validations.get(source_key, {}), source_key)
        )

    targets = _target_rows(configs, snapshot, references, state_map, registry_map, registry_ids)
    # Remove any direct target.entity_id that was eliminated by an indirect exclusion
    # (e.g. target.exclude.area_id) and is not referenced anywhere else in the item.
    active_target_entities = {eid for t in targets for eid in t.get("entity_ids", [])}
    excluded_all = {eid for t in targets for eid in t.get("excluded_entity_ids", [])}
    for eid in excluded_all - active_target_entities:
        if eid in non_target_refs:
            references[eid] = set(non_target_refs[eid])
        else:
            references.pop(eid, None)
    compatibility.extend(_target_findings(targets))
    compatibility.extend(_button_capability_findings(configs, targets, state_map, registry_map))
    entities = [
        _entity_row(entity_id, references[entity_id], snapshot, state_map, registry_map, device_map)
        for entity_id in sorted(references)
    ]
    return entities, targets, _dedupe_findings(compatibility)


def _config_fingerprint(configs: list[tuple[str, dict[str, Any]]]) -> str:
    encoded = json.dumps([config for _, config in configs], sort_keys=True, default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _analysis_failure(error: Exception) -> dict[str, Any]:
    return {
        "code": "analysis_failed",
        "severity": "error",
        "path": "$",
        "message": (
            "Automation Inspector could not analyze this configuration "
            f"({type(error).__name__}: {error}). Other items were inspected normally. "
            "Please report this with the App log."
        ),
        "current": None,
        "replacement": None,
        "docs_url": None,
    }


def _analyze_automation(
    *,
    domain: str,
    key: str,
    state: dict[str, Any] | None,
    configs: list[tuple[str, dict[str, Any]]],
    config_id: str | None,
    loaded: bool,
    snapshot: SourceSnapshot,
    state_map: Mapping[str, dict[str, Any]],
    registry_map: Mapping[str, dict[str, Any]],
    registry_ids: Mapping[str, str],
    device_map: Mapping[str, dict[str, Any]],
    known_domains: set[str],
    latest_traces: Mapping[str, dict[str, Any]],
    not_triggered_counts: Mapping[str, int],
) -> dict[str, Any]:
    attributes = state.get("attributes", {}) if state else {}
    if not isinstance(attributes, dict):
        attributes = {}
    configuration_available = bool(configs) and all(
        not source_key.startswith("attributes:") for source_key, _ in configs
    )
    config_hash = None
    try:
        if configuration_available:
            config_hash = _config_fingerprint(configs)
        entities, targets, compatibility = _dependency_analysis(
            configs,
            snapshot,
            state_map,
            registry_map,
            registry_ids,
            device_map,
            known_domains,
        )
        repairs = _repair_findings(
            domain,
            key if loaded else None,
            config_id,
            snapshot.repair_issues,
        )
        if repairs:
            compatibility = _dedupe_findings([*compatibility, *repairs])
    except Exception as exc:
        # Unexpected configuration shapes must not blank the whole report (#39).
        LOG.exception("Unable to analyze %s; other items are unaffected", key)
        entities, targets, compatibility = [], [], [_analysis_failure(exc)]

    trace = _trace_info(domain, config_id, latest_traces, snapshot.trace_details)
    not_triggered_traces = not_triggered_counts.get(f"{domain}:{config_id}", 0) if config_id else 0
    trace_is_issue = bool(
        trace
        and (
            trace.get("error")
            or trace.get("template_errors")
            or trace.get("script_execution") in {"error", "failed_max_runs"}
        )
    )
    bad_entities = sum(1 for entity in entities if not entity["ok"])
    compatibility_errors = sum(
        1 for finding in compatibility if finding["severity"] in {"error", "warning"}
    )
    state_value = str(state.get("state")) if state is not None else None
    if not loaded:
        status = "not_loaded"
    elif state_value == "on" or (domain == "script" and state_value != "unavailable"):
        status = "enabled"
    elif state_value == "unavailable":
        status = "unavailable"
    else:
        status = "disabled"

    primary_config = configs[0][1] if configs else {}
    restored = attributes.get("restored") is True
    configuration_source = "attributes"
    if configuration_available:
        configuration_source = (
            "runtime" if configs[0][0].startswith("runtime:") else "automations_file"
        )
    warnings: list[str] = []
    if loaded and key in snapshot.automation_config_errors:
        warnings.append(snapshot.automation_config_errors[key])
    if loaded and domain == "script" and key in snapshot.script_config_errors:
        warnings.append(snapshot.script_config_errors[key])
    if restored:
        warnings.append(
            f"Home Assistant marks this {domain} as a restored placeholder. "
            "Its state entry does not confirm that the integration loaded it. "
            "Check Repairs and Home Assistant Core logs before changing or deleting it."
        )
    elif status == "unavailable":
        warnings.append(
            f"Home Assistant reports this {domain} as unavailable. "
            "An editable configuration does not prove that it loaded successfully. "
            "Check Repairs and Home Assistant Core logs."
        )
    if "use_blueprint" in primary_config:
        warnings.append("Blueprint analysis is limited to its configured inputs.")

    # YAML scalars such as unquoted dates must not make the report unserializable.
    friendly_name = str(
        attributes.get("friendly_name") or primary_config.get("alias") or config_id or key
    )
    mode = primary_config.get("mode")
    return {
        "entity_id": key if loaded else None,
        "domain": domain,
        "item_type": "automation" if domain == "automation" else "script",
        "friendly_name": friendly_name,
        "enabled": status == "enabled",
        "loaded": loaded,
        "status": status,
        "state": state_value,
        "restored": restored,
        "config_id": config_id,
        "config_hash": config_hash,
        "configuration_available": configuration_available,
        "configuration_source": configuration_source,
        "last_triggered": attributes.get("last_triggered"),
        "mode": None if mode is None else str(mode),
        "source": "runtime" if loaded else "automations_file",
        "entities": entities,
        "targets": targets,
        "compatibility_issues": compatibility,
        "trace": trace,
        "not_triggered_traces": not_triggered_traces,
        "warnings": warnings,
        "issue_count": (
            bad_entities
            + compatibility_errors
            + int(trace_is_issue)
            + int(status in {"not_loaded", "unavailable"})
        ),
    }


def _claim_file_automation(
    config_id: str | None,
    runtime_config: dict[str, Any] | None,
    file_by_id: Mapping[str, list[FileAutomation]],
    matched_file_keys: set[str],
) -> FileAutomation | None:
    """Match at most one file entry to one runtime automation."""
    if not config_id:
        return None
    candidates = [
        automation
        for automation in file_by_id.get(config_id, [])
        if automation.key not in matched_file_keys
    ]
    if not candidates:
        return None
    if runtime_config is not None:
        for candidate in candidates:
            if candidate.config == runtime_config:
                return candidate
    return candidates[0]


def build_inspection(snapshot: SourceSnapshot, settings: Settings) -> dict[str, Any]:
    """Convert raw Home Assistant data into the versioned public API model."""
    started = time.perf_counter()
    state_map = {
        str(state["entity_id"]): state
        for state in snapshot.states
        if isinstance(state.get("entity_id"), str)
    }
    registry_map = {
        str(entry["entity_id"]): entry
        for entry in snapshot.entity_registry
        if isinstance(entry.get("entity_id"), str)
    }
    registry_ids = {
        entry["id"]: entry["entity_id"]
        for entry in snapshot.entity_registry
        if isinstance(entry.get("id"), str) and isinstance(entry.get("entity_id"), str)
    }
    device_map = {
        str(device["id"]): device
        for device in snapshot.device_registry
        if isinstance(device.get("id"), str)
    }
    known_domains = {
        entity_id.split(".", 1)[0]
        for entity_id in set(state_map) | set(registry_map)
        if "." in entity_id
    } | set(snapshot.service_descriptions)
    file_by_id: dict[str, list[FileAutomation]] = {}
    for automation in snapshot.file_automations:
        if automation.config_id:
            file_by_id.setdefault(automation.config_id, []).append(automation)

    latest_traces = _latest_traces(snapshot.traces)
    not_triggered_counts = _not_triggered_counts(snapshot.traces)
    automations: dict[str, dict[str, Any]] = {}
    scripts: dict[str, dict[str, Any]] = {}
    matched_file_keys: set[str] = set()
    for entity_id, state in sorted(state_map.items()):
        if not entity_id.startswith("automation."):
            continue
        attributes = state.get("attributes", {})
        if not isinstance(attributes, dict):
            attributes = {}
        raw_config_id = attributes.get("id")
        config_id = str(raw_config_id) if raw_config_id is not None else None
        runtime_config = snapshot.automation_configs.get(entity_id)
        file_automation = _claim_file_automation(
            config_id, runtime_config, file_by_id, matched_file_keys
        )
        if file_automation:
            matched_file_keys.add(file_automation.key)
            if config_id:
                for candidate in file_by_id.get(config_id, []):
                    if candidate.config == file_automation.config:
                        matched_file_keys.add(candidate.key)
        if not settings.include_disabled and state.get("state") != "on":
            continue

        configs: list[tuple[str, dict[str, Any]]] = []
        if runtime_config:
            configs.append((f"runtime:{entity_id}", runtime_config))
        elif file_automation:
            configs.append((file_automation.key, file_automation.config))
        if not configs:
            configs.append((f"attributes:{entity_id}", attributes))
        automations[entity_id] = _analyze_automation(
            domain="automation",
            key=entity_id,
            state=state,
            configs=configs,
            config_id=config_id,
            loaded=True,
            snapshot=snapshot,
            state_map=state_map,
            registry_map=registry_map,
            registry_ids=registry_ids,
            device_map=device_map,
            known_domains=known_domains,
            latest_traces=latest_traces,
            not_triggered_counts=not_triggered_counts,
        )

    for entity_id, state in sorted(state_map.items()):
        if not entity_id.startswith("script."):
            continue
        attributes = state.get("attributes", {})
        if not isinstance(attributes, dict):
            attributes = {}
        registry = registry_map.get(entity_id, {})
        raw_config_id = registry.get("unique_id") if registry.get("platform") == "script" else None
        if not isinstance(raw_config_id, str) or not raw_config_id:
            raw_config_id = attributes.get("id") or entity_id.split(".", 1)[1]
        config_id = str(raw_config_id) if raw_config_id is not None else None
        runtime_config = snapshot.script_configs.get(entity_id)

        script_configs: list[tuple[str, dict[str, Any]]] = []
        if runtime_config:
            script_configs.append((f"runtime:{entity_id}", runtime_config))
        else:
            script_configs.append((f"attributes:{entity_id}", attributes))
        scripts[entity_id] = _analyze_automation(
            domain="script",
            key=entity_id,
            state=state,
            configs=script_configs,
            config_id=config_id,
            loaded=True,
            snapshot=snapshot,
            state_map=state_map,
            registry_map=registry_map,
            registry_ids=registry_ids,
            device_map=device_map,
            known_domains=known_domains,
            latest_traces=latest_traces,
            not_triggered_counts=not_triggered_counts,
        )

    for file_automation in snapshot.file_automations:
        if file_automation.key in matched_file_keys:
            continue
        key = f"unloaded:{file_automation.config_id or file_automation.index}"
        if key in automations:
            key = f"{key}:{file_automation.index}"
        automations[key] = _analyze_automation(
            domain="automation",
            key=key,
            state=None,
            configs=[(file_automation.key, file_automation.config)],
            config_id=file_automation.config_id,
            loaded=False,
            snapshot=snapshot,
            state_map=state_map,
            registry_map=registry_map,
            registry_ids=registry_ids,
            device_map=device_map,
            known_domains=known_domains,
            latest_traces=latest_traces,
            not_triggered_counts=not_triggered_counts,
        )

    all_referenced = {
        entity["id"]
        for item in [*automations.values(), *scripts.values()]
        for entity in item["entities"]
    }
    helper_ids = [
        entity_id
        for entity_id in sorted(set(state_map) | set(registry_map))
        if entity_id.split(".", 1)[0] in HELPER_DOMAINS
    ]
    unreferenced_helpers = []
    for entity_id in helper_ids:
        if entity_id in all_referenced:
            continue
        state = state_map.get(entity_id, {})
        attributes = state.get("attributes", {})
        if not isinstance(attributes, dict):
            attributes = {}
        registry = registry_map.get(entity_id, {})
        value, status = _entity_status(entity_id, state_map, registry_map)
        unreferenced_helpers.append(
            {
                "id": entity_id,
                "name": _display_name(attributes, registry, device_map, entity_id),
                "state": value,
                "status": status,
            }
        )

    entity_rows = [
        entity for item in [*automations.values(), *scripts.values()] for entity in item["entities"]
    ]
    compatibility_rows = [
        finding
        for item in [*automations.values(), *scripts.values()]
        for finding in item["compatibility_issues"]
        if finding["severity"] in {"error", "warning"}
    ]
    unresolved_targets = sum(
        len(target.get(field, []))
        for item in [*automations.values(), *scripts.values()]
        for target in item["targets"]
        for field in (
            "missing_devices",
            "missing_areas",
            "missing_floors",
            "missing_labels",
            "missing_excluded_devices",
            "missing_excluded_areas",
            "missing_excluded_floors",
            "missing_excluded_labels",
        )
    )
    trace_failures = sum(
        1
        for item in [*automations.values(), *scripts.values()]
        if item["trace"]
        and (
            item["trace"].get("error")
            or item["trace"].get("template_errors")
            or item["trace"].get("script_execution") in {"error", "failed_max_runs"}
        )
    )
    warnings = list(snapshot.warnings)
    failed_items = sorted(
        key
        for key, item in [*automations.items(), *scripts.items()]
        if any(finding["code"] == "analysis_failed" for finding in item["compatibility_issues"])
    )
    if failed_items:
        listed = ", ".join(failed_items[:5]) + (" and others" if len(failed_items) > 5 else "")
        warnings.append(
            f"Automation Inspector could not analyze {len(failed_items)} item(s): {listed}. "
            "Other items were inspected normally. Please report this with the App log."
        )
    active_repairs = sum(1 for issue in snapshot.repair_issues if issue.get("ignored") is not True)
    ha_config = snapshot.home_assistant_config
    return {
        "schema_version": 2,
        "app_version": APP_VERSION,
        "generated_at": datetime.now(UTC).isoformat(),
        "home_assistant": {
            "version": ha_config.get("version"),
            "location_name": ha_config.get("location_name"),
            "frontend_url": ha_config.get("external_url") or ha_config.get("internal_url"),
            "active_repairs": active_repairs,
        },
        "summary": {
            "automations": len(automations),
            "scripts": len(scripts),
            "inspected_items": len(automations) + len(scripts),
            "enabled": sum(1 for item in automations.values() if item["enabled"]),
            "enabled_scripts": sum(1 for item in scripts.values() if item["enabled"]),
            "disabled": sum(1 for item in automations.values() if item["status"] == "disabled"),
            "disabled_scripts": sum(1 for item in scripts.values() if item["status"] == "disabled"),
            "unloaded": sum(1 for item in automations.values() if not item["loaded"]),
            "dependency_references": len(entity_rows),
            "unique_entities": len({row["id"] for row in entity_rows}),
            "missing_entities": sum(1 for row in entity_rows if row["status"] == "missing"),
            "unavailable_entities": sum(1 for row in entity_rows if row["status"] == "unavailable"),
            "unknown_entities": sum(1 for row in entity_rows if row["status"] == "unknown"),
            "disabled_entities": sum(1 for row in entity_rows if row["status"] == "disabled"),
            "automations_with_issues": sum(
                1 for item in automations.values() if item["issue_count"] > 0
            ),
            "scripts_with_issues": sum(1 for item in scripts.values() if item["issue_count"] > 0),
            "items_with_issues": sum(
                1 for item in [*automations.values(), *scripts.values()] if item["issue_count"] > 0
            ),
            "compatibility_issues": len(compatibility_rows),
            "unresolved_targets": unresolved_targets,
            "trace_failures": trace_failures,
            "helpers": len(helper_ids),
            "unreferenced_helpers": len(unreferenced_helpers),
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
        },
        "automations": automations,
        "scripts": scripts,
        "unreferenced_helpers": unreferenced_helpers,
        "orphans": [helper["id"] for helper in unreferenced_helpers],
        "warnings": warnings,
    }


class DependencyMapBuilder:
    """Orchestrate file scanning, Home Assistant retrieval, and analysis."""

    def __init__(self, settings: Settings, client: HomeAssistantClient | None = None) -> None:
        self.settings = settings
        self.client = client or HomeAssistantClient(settings)

    async def build(self) -> dict[str, Any]:
        file_scan = await scan_automations_file(
            self.settings.automations_file, self.settings.scan_automations_file
        )
        snapshot = await self.client.fetch_snapshot(file_scan.automations)
        snapshot.warnings.extend(file_scan.warnings)
        return build_inspection(snapshot, self.settings)


async def build_map() -> dict[str, Any]:
    """Compatibility entry point for legacy imports."""
    settings = Settings.load()
    return await DependencyMapBuilder(settings).build()


build_dependency_map = build_map

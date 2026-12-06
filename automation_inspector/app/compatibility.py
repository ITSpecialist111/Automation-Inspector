"""Static compatibility checks for modern Home Assistant automation syntax."""

from __future__ import annotations

import re
from typing import Any

from app.references import _runtime_config

RELEASE_NOTES_URL = (
    "https://www.home-assistant.io/blog/2026/07/01/release-20267/#backward-incompatible-changes"
)
HA_2026_12_RELEASE_URL = "https://www.home-assistant.io/blog/2026/12/02/release-202612/"
TARGET_EXCLUDE_DOCS_URL = "https://www.home-assistant.io/docs/automation/targets/#excluding-targets"
TARGET_SELECTOR_KEYS = ("entity_id", "device_id", "area_id", "floor_id", "label_id")

DEPRECATED_BUTTON_EVENT_TYPES = {
    "multi_press_end": "multi_press",
    "multi_press_ongoing": "multi_press",
}
TEMPLATE_MULTI_PRESS_COUNT_RE = re.compile(
    r"""(?:is_state_attr|state_attr)\s*\(\s*['"]event\.[a-z0-9_]+['"]\s*,\s*['"]multi_press_count['"]"""
    r"""|states\.event\.[a-z0-9_]+\.attributes\.multi_press_count\b"""
    r"""|states\[['"]event\.[a-z0-9_]+['"]\]\.attributes\[['"]multi_press_count['"]\]""",
    re.IGNORECASE,
)
TEMPLATE_DEPRECATED_BUTTON_EVENT_RE = re.compile(
    r"""is_state_attr\s*\(\s*['"]event\.[a-z0-9_]+['"]\s*,\s*['"]event_type['"]\s*,\s*"""
    r"""['"](multi_press_end|multi_press_ongoing)['"]""",
    re.IGNORECASE,
)

TRIGGER_RENAMES = {
    "battery.low": "battery.became_low",
    "battery.not_low": "battery.no_longer_low",
    "lawn_mower.docked": "lawn_mower.returned_to_dock",
    "schedule.turned_off": "schedule.block_ended",
    "schedule.turned_on": "schedule.block_started",
    "timer.time_remaining": "timer.remaining_time_reached",
    "update.update_became_available": "update.became_available",
    "vacuum.docked": "vacuum.returned_to_dock",
}

CONDITION_RENAMES = {
    "climate.target_humidity": "climate.is_target_humidity",
    "climate.target_temperature": "climate.is_target_temperature",
}


def _path(parent: str, key: str | int) -> str:
    return f"{parent}[{key}]" if isinstance(key, int) else f"{parent}.{key}"


def inspect_compatibility(config: dict[str, Any]) -> list[dict[str, Any]]:
    """Return actionable compatibility findings for one automation config."""
    findings: list[dict[str, Any]] = []

    def add(
        *,
        code: str,
        severity: str,
        path: str,
        message: str,
        current: str | None = None,
        replacement: str | None = None,
        docs_url: str | None = None,
    ) -> None:
        findings.append(
            {
                "code": code,
                "severity": severity,
                "path": path,
                "message": message,
                "current": current,
                "replacement": replacement,
                "docs_url": docs_url,
            }
        )

    def walk(value: Any, current_path: str) -> None:
        if isinstance(value, list):
            for index, item in enumerate(value):
                walk(item, _path(current_path, index))
            return
        if not isinstance(value, dict):
            return

        trigger_value = value.get("trigger", value.get("platform"))
        if isinstance(trigger_value, str) and trigger_value in TRIGGER_RENAMES:
            replacement = TRIGGER_RENAMES[trigger_value]
            key = "trigger" if "trigger" in value else "platform"
            add(
                code="ha_2026_7_trigger_renamed",
                severity="error",
                path=_path(current_path, key),
                message=(
                    f"Home Assistant 2026.7 removed trigger '{trigger_value}'; use '{replacement}'."
                ),
                current=trigger_value,
                replacement=replacement,
                docs_url=RELEASE_NOTES_URL,
            )

        condition_value = value.get("condition")
        if isinstance(condition_value, str) and condition_value in CONDITION_RENAMES:
            replacement = CONDITION_RENAMES[condition_value]
            add(
                code="ha_2026_7_condition_renamed",
                severity="error",
                path=_path(current_path, "condition"),
                message=(
                    f"Home Assistant 2026.7 removed condition '{condition_value}'; "
                    f"use '{replacement}'."
                ),
                current=condition_value,
                replacement=replacement,
                docs_url=RELEASE_NOTES_URL,
            )

        options = value.get("options")
        if (
            isinstance(trigger_value, str)
            and isinstance(value.get("target"), dict)
            and isinstance(options, dict)
            and options.get("behavior") in {"any", "last"}
        ):
            current = str(options["behavior"])
            replacement = "each" if current == "any" else "all"
            add(
                code="deprecated_target_behavior",
                severity="warning",
                path=_path(_path(current_path, "options"), "behavior"),
                message=(f"Target behavior '{current}' is deprecated; use '{replacement}'."),
                current=current,
                replacement=replacement,
                docs_url="https://www.home-assistant.io/docs/automation/trigger/",
            )

        if "platform" in value and isinstance(value.get("platform"), str):
            add(
                code="legacy_trigger_platform_key",
                severity="info",
                path=_path(current_path, "platform"),
                message="Use the modern 'trigger' key instead of 'platform'.",
                current="platform",
                replacement="trigger",
                docs_url="https://www.home-assistant.io/docs/automation/trigger/",
            )

        if "service" in value and isinstance(value.get("service"), str):
            add(
                code="legacy_service_action_key",
                severity="info",
                path=_path(current_path, "service"),
                message="Use the modern 'action' key instead of 'service'.",
                current="service",
                replacement="action",
                docs_url="https://www.home-assistant.io/docs/automation/action/",
            )

        raw_target = value.get("target")
        if isinstance(raw_target, dict) and "exclude" in raw_target:
            raw_exclude = raw_target.get("exclude")
            if isinstance(raw_exclude, dict) and "exclude" in raw_exclude:
                add(
                    code="nested_target_exclude",
                    severity="error",
                    path=_path(_path(current_path, "target"), "exclude"),
                    message=(
                        "Home Assistant does not allow nested 'exclude' blocks inside a target."
                    ),
                    current="exclude",
                    replacement=None,
                    docs_url=TARGET_EXCLUDE_DOCS_URL,
                )
            has_positive_selector = False
            for selector_key in TARGET_SELECTOR_KEYS:
                raw_val = raw_target.get(selector_key)
                values = raw_val if isinstance(raw_val, list) else [raw_val]
                if any(
                    isinstance(item, str) and item.strip() and item.strip().lower() != "none"
                    for item in values
                ):
                    has_positive_selector = True
                    break
            if not has_positive_selector:
                add(
                    code="exclude_only_target",
                    severity="warning",
                    path=_path(current_path, "target"),
                    message=(
                        "Target contains only 'exclude' without any entity, device, area, floor, "
                        "or label selector; Home Assistant matches no entities."
                    ),
                    current="exclude",
                    replacement=None,
                    docs_url=TARGET_EXCLUDE_DOCS_URL,
                )

        raw_entity_ids = value.get("entity_id")
        entity_candidates = raw_entity_ids if isinstance(raw_entity_ids, list) else [raw_entity_ids]
        targets_event_entity = any(
            isinstance(ent, str) and ent.strip().lower().startswith("event.")
            for ent in entity_candidates
        )
        attribute_name = value.get("attribute")
        if attribute_name == "multi_press_count" and targets_event_entity:
            add(
                code="ha_2026_12_deprecated_button_attribute",
                severity="warning",
                path=_path(current_path, "attribute"),
                message=(
                    "Button event attribute 'multi_press_count' is deprecated in Home Assistant "
                    "2026.12 (removed in 2027.5); use 'press_count' or a 'button.pressed' trigger."
                ),
                current="multi_press_count",
                replacement="press_count",
                docs_url=HA_2026_12_RELEASE_URL,
            )

        if attribute_name == "event_type" or targets_event_entity:
            for state_key in ("to", "from", "state"):
                raw_states = value.get(state_key)
                candidates = raw_states if isinstance(raw_states, list) else [raw_states]
                for candidate in candidates:
                    if isinstance(candidate, str) and candidate in DEPRECATED_BUTTON_EVENT_TYPES:
                        replacement = DEPRECATED_BUTTON_EVENT_TYPES[candidate]
                        add(
                            code="ha_2026_12_deprecated_button_event",
                            severity="warning",
                            path=_path(current_path, state_key),
                            message=(
                                f"Button event type '{candidate}' is deprecated in Home Assistant "
                                f"2026.12 (removed in 2027.5); use '{replacement}' or a "
                                "'button.pressed' trigger with 'press_count'."
                            ),
                            current=candidate,
                            replacement=replacement,
                            docs_url=HA_2026_12_RELEASE_URL,
                        )

        for key, child in value.items():
            if str(key) == "description":
                continue
            if isinstance(child, str) and ("{{" in child or "{%" in child):
                if TEMPLATE_MULTI_PRESS_COUNT_RE.search(child):
                    add(
                        code="ha_2026_12_deprecated_button_attribute",
                        severity="warning",
                        path=_path(current_path, str(key)),
                        message=(
                            "Button event attribute 'multi_press_count' is deprecated in "
                            "Home Assistant 2026.12 (removed in 2027.5); use 'press_count' or a "
                            "'button.pressed' trigger."
                        ),
                        current="multi_press_count",
                        replacement="press_count",
                        docs_url=HA_2026_12_RELEASE_URL,
                    )
                for match in TEMPLATE_DEPRECATED_BUTTON_EVENT_RE.finditer(child):
                    current_event = match.group(1).lower()
                    replacement = DEPRECATED_BUTTON_EVENT_TYPES[current_event]
                    add(
                        code="ha_2026_12_deprecated_button_event",
                        severity="warning",
                        path=_path(current_path, str(key)),
                        message=(
                            f"Button event type '{current_event}' is deprecated in "
                            f"Home Assistant 2026.12 (removed in 2027.5); use '{replacement}' "
                            "or a 'button.pressed' trigger with 'press_count'."
                        ),
                        current=current_event,
                        replacement=replacement,
                        docs_url=HA_2026_12_RELEASE_URL,
                    )
            walk(child, _path(current_path, str(key)))

    for singular, plural in (
        ("trigger", "triggers"),
        ("condition", "conditions"),
        ("action", "actions"),
    ):
        if singular in config and plural not in config:
            add(
                code="legacy_top_level_key",
                severity="info",
                path=f"$.{singular}",
                message=f"Use the modern top-level '{plural}' key.",
                current=singular,
                replacement=plural,
                docs_url="https://www.home-assistant.io/docs/automation/yaml/",
            )

    walk(_runtime_config(config), "$")
    unique: dict[tuple[str, str, str | None], dict[str, Any]] = {}
    for finding in findings:
        unique[(finding["code"], finding["path"], finding["current"])] = finding
    return list(unique.values())

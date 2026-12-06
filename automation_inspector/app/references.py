"""Extract direct entity references and Home Assistant target selections."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from jinja2 import Environment, TemplateSyntaxError, nodes

# Case-aware boundaries keep mixed-case text from yielding truncated fragments.
ENTITY_ID_RE = re.compile(r"(?<![A-Za-z0-9_])([a-z_][a-z0-9_]*\.[a-z0-9_]+)(?![A-Za-z0-9_.])")
TEMPLATE_ENTITY_RE = re.compile(
    r"(?:states|is_state|is_state_attr|state_attr|expand|has_value|entity_name|state_translated)"
    r"\s*\(\s*['\"]([a-z_][a-z0-9_]*\.[a-z0-9_]+)['\"]"
)
TEMPLATE_ENVIRONMENT = Environment(
    autoescape=True, extensions=["jinja2.ext.loopcontrols", "jinja2.ext.do"]
)
TEMPLATE_ENTITY_FUNCTIONS = {
    "entity_name",
    "expand",
    "has_value",
    "is_state",
    "is_state_attr",
    "state_attr",
    "state_translated",
    "states",
}

TARGET_KEYS = ("entity_id", "device_id", "area_id", "floor_id", "label_id")
# Home Assistant's special target selectors and validators for entity and registry IDs
# (homeassistant.const.ENTITY_MATCH_*, homeassistant.core.VALID_ENTITY_ID, cv.fake_uuid4_hex).
ENTITY_MATCH_ALL = "all"
ENTITY_MATCH_NONE = "none"
VALID_ENTITY_ID_RE = re.compile(r"(?!.+__)(?!_)[\da-z_]+(?<!_)\.(?!_)[\da-z_]+(?<!_)")
ENTITY_REGISTRY_ID_RE = re.compile(r"[0-9a-f]{32}")
COMPONENT_KEYS = {"trigger", "platform", "condition", "action", "service"}
ENTITY_VALUE_KEYS = {
    "entity_id",
    "entity",
    "zone",
    "at",
    "above",
    "below",
    "temperature_entity_id",
    "humidity_entity_id",
}

STANDARD_DOMAINS = frozenset(
    {
        "ai_task",
        "air_quality",
        "alarm_control_panel",
        "assist_satellite",
        "automation",
        "binary_sensor",
        "button",
        "calendar",
        "camera",
        "climate",
        "conversation",
        "counter",
        "cover",
        "date",
        "datetime",
        "device_tracker",
        "event",
        "fan",
        "group",
        "humidifier",
        "image",
        "input_boolean",
        "input_button",
        "input_datetime",
        "input_number",
        "input_select",
        "input_text",
        "lawn_mower",
        "light",
        "lock",
        "media_player",
        "notify",
        "number",
        "person",
        "remote",
        "scene",
        "schedule",
        "script",
        "select",
        "sensor",
        "siren",
        "stt",
        "sun",
        "switch",
        "text",
        "time",
        "timer",
        "timer_list",
        "todo",
        "tts",
        "update",
        "vacuum",
        "valve",
        "wake_word",
        "water_heater",
        "weather",
        "zone",
    }
)


def _as_strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple, set)):
        return [item for item in value if isinstance(item, str)]
    return []


def normalize_target(value: Any) -> dict[str, list[str]]:
    """Normalize a target to sorted lists, expanding selectors as Home Assistant does.

    Static entity strings may be comma-separated. A scalar ``none`` device, area, floor,
    or label selector selects nothing.
    """
    if not isinstance(value, dict):
        return {}
    normalized: dict[str, list[str]] = {}
    for key in TARGET_KEYS:
        raw = value.get(key)
        if key != "entity_id" and isinstance(raw, str) and raw.strip() == ENTITY_MATCH_NONE:
            continue
        if key == "entity_id" and isinstance(raw, str) and not _is_template(raw):
            items = raw.split(",")
        else:
            items = _as_strings(raw)
        values = sorted({item.strip() for item in items if item.strip()})
        if values:
            normalized[key] = values
    return normalized


def target_key(target: dict[str, list[str]]) -> str:
    return json.dumps(target, sort_keys=True, separators=(",", ":"))


def _is_template(value: str) -> bool:
    return any(marker in value for marker in ("{{", "{%", "{#"))


def _template_state_entity(node: nodes.Node) -> str | None:
    parts: list[str] = []
    while isinstance(node, (nodes.Getattr, nodes.Getitem)):
        if isinstance(node, nodes.Getattr):
            parts.append(node.attr)
        elif isinstance(node.arg, nodes.Const) and isinstance(node.arg.value, str):
            parts.append(node.arg.value)
        else:
            return None
        node = node.node
    if not isinstance(node, nodes.Name) or node.name != "states":
        return None
    path = ".".join(reversed(parts)).split(".")
    entity_id = ".".join(path[:2])
    return entity_id if ENTITY_ID_RE.fullmatch(entity_id) else None


def _template_references(value: str) -> tuple[set[str], set[str]]:
    try:
        template = TEMPLATE_ENVIRONMENT.parse(value)
    except (TemplateSyntaxError, RecursionError):
        explicit = set(TEMPLATE_ENTITY_RE.findall(value))
        return explicit, explicit

    candidates: set[str] = set()
    explicit = set()
    for literal in template.find_all((nodes.Const, nodes.TemplateData)):
        text = literal.value if isinstance(literal, nodes.Const) else literal.as_const()
        if isinstance(text, str):
            candidates.update(ENTITY_ID_RE.findall(text))
    for access in template.find_all((nodes.Getattr, nodes.Getitem)):
        entity_id = _template_state_entity(access)
        if entity_id:
            explicit.add(entity_id)
    for call in template.find_all(nodes.Call):
        if isinstance(call.node, nodes.Name) and call.node.name in TEMPLATE_ENTITY_FUNCTIONS:
            arguments = call.args if call.node.name == "expand" else call.args[:1]
            for argument in arguments:
                for constant in [argument, *argument.find_all(nodes.Const)]:
                    if isinstance(constant, nodes.Const) and isinstance(constant.value, str):
                        explicit.update(ENTITY_ID_RE.findall(constant.value))
    return candidates | explicit, explicit


def _runtime_config(config: dict[str, Any]) -> dict[str, Any]:
    fields = config.get("fields")
    if not isinstance(fields, dict):
        return config
    return {
        **config,
        "fields": {
            name: {"default": field["default"]}
            for name, field in fields.items()
            if isinstance(field, dict) and "default" in field
        },
    }


def _partition_target(
    target: dict[str, list[str]],
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    static: dict[str, list[str]] = {}
    dynamic: dict[str, list[str]] = {}
    for key, values in target.items():
        static_values = [value for value in values if not _is_template(value)]
        dynamic_values = [value for value in values if _is_template(value)]
        if static_values:
            static[key] = static_values
        if dynamic_values:
            dynamic[key] = dynamic_values
    return static, dynamic


def _classify_target_entities(values: list[str]) -> tuple[list[str], tuple[str, ...], str | None]:
    """Split static entity selectors into entity IDs, registry IDs, and all/none.

    Mirrors Home Assistant's action target schema: entity IDs are case-insensitive,
    while registry entry IDs must be lowercase. Invalid values are dropped because
    Home Assistant's own validation reports them.
    """
    entity_ids: set[str] = set()
    registry_ids: set[str] = set()
    match: str | None = None
    for value in values:
        candidate = value.lower()
        if candidate in {ENTITY_MATCH_ALL, ENTITY_MATCH_NONE}:
            match = candidate
        elif VALID_ENTITY_ID_RE.fullmatch(candidate):
            entity_ids.add(candidate)
        elif ENTITY_REGISTRY_ID_RE.fullmatch(value):
            registry_ids.add(value)
    return sorted(entity_ids), tuple(sorted(registry_ids)), match


@dataclass(frozen=True, slots=True)
class TargetUse:
    """A target selection and the trigger, condition, or action that owns it.

    ``target`` holds only static selectors accepted by ``extract_from_target``.
    Registry entry IDs and Home Assistant's ``all``/``none`` entity selectors are
    kept separately because that command rejects them. ``exclude_target`` mirrors
    the same split for Home Assistant 2026.11+ ``target.exclude`` blocks.
    """

    path: str
    kind: str
    component: str | None
    target: dict[str, list[str]]
    dynamic_target: dict[str, list[str]]
    entity_registry_ids: tuple[str, ...] = ()
    entity_match: str | None = None
    exclude_target: dict[str, list[str]] = field(default_factory=dict)
    exclude_dynamic_target: dict[str, list[str]] = field(default_factory=dict)
    exclude_entity_registry_ids: tuple[str, ...] = ()
    exclude_entity_match: str | None = None

    @property
    def key(self) -> str:
        return target_key(self.target)

    @property
    def exclude_key(self) -> str:
        return target_key(self.exclude_target)


def _split_target_block(
    raw_block: Any,
) -> tuple[dict[str, list[str]], dict[str, list[str]], tuple[str, ...], str | None]:
    normalized = normalize_target(raw_block)
    static_target, dynamic_target = _partition_target(normalized)
    entity_ids, registry_ids, entity_match = _classify_target_entities(
        static_target.pop("entity_id", [])
    )
    target = {"entity_id": entity_ids, **static_target} if entity_ids else static_target
    return target, dynamic_target, registry_ids, entity_match


def iter_target_uses(config: dict[str, Any]) -> list[TargetUse]:
    """Find targets and the trigger, condition, or action that owns each target."""
    uses: list[TargetUse] = []

    def walk(value: Any, path: str) -> None:
        if isinstance(value, list):
            for index, item in enumerate(value):
                walk(item, f"{path}[{index}]")
            return
        if not isinstance(value, dict):
            return

        raw_target = value.get("target")
        target, dynamic_target, registry_ids, entity_match = _split_target_block(raw_target)
        raw_exclude = raw_target.get("exclude") if isinstance(raw_target, dict) else None
        (
            exclude_target,
            exclude_dynamic_target,
            exclude_registry_ids,
            exclude_entity_match,
        ) = _split_target_block(raw_exclude)
        if target or dynamic_target or registry_ids or entity_match:
            if isinstance(value.get("trigger", value.get("platform")), str):
                kind = "trigger"
                component = str(value.get("trigger", value.get("platform")))
            elif isinstance(value.get("condition"), str):
                kind = "condition"
                component = str(value["condition"])
            elif isinstance(value.get("action", value.get("service")), str):
                kind = "action"
                component = str(value.get("action", value.get("service")))
            else:
                kind = "target"
                component = None
            uses.append(
                TargetUse(
                    f"{path}.target",
                    kind,
                    component,
                    target,
                    dynamic_target,
                    registry_ids,
                    entity_match,
                    exclude_target,
                    exclude_dynamic_target,
                    exclude_registry_ids,
                    exclude_entity_match,
                )
            )

        for key, child in value.items():
            if key != "target":
                walk(child, f"{path}.{key}")

    walk(_runtime_config(config), "$")
    return uses


def collect_entity_references(
    config: dict[str, Any], known_domains: Iterable[str]
) -> dict[str, set[str]]:
    """Extract explicit and templated entity IDs while excluding service/component names."""
    domains = set(known_domains) | set(STANDARD_DOMAINS)
    references: dict[str, set[str]] = {}

    def add(entity_id: str, source: str) -> None:
        references.setdefault(entity_id, set()).add(source)

    def scan_string(value: str, key: str | None, excluded: frozenset[str] = frozenset()) -> None:
        if key in {"description", "event_type"}:
            return
        exact = ENTITY_ID_RE.fullmatch(value.strip())
        if exact and key in COMPONENT_KEYS:
            return
        templated = _is_template(value)
        if templated:
            candidates, explicit = _template_references(value)
            for entity_id in candidates:
                if entity_id in excluded:
                    continue
                if entity_id in explicit or entity_id.split(".", 1)[0] in domains:
                    add(entity_id, "template" if entity_id in explicit else "template_value")
            return
        explicit_key = key in ENTITY_VALUE_KEYS and not templated
        # Home Assistant lowercases entity IDs in explicit entity fields (cv.entity_id).
        for entity_id in ENTITY_ID_RE.findall(value.lower() if explicit_key else value):
            if entity_id in excluded:
                continue
            domain = entity_id.split(".", 1)[0]
            if explicit_key or domain in domains:
                add(entity_id, "explicit" if explicit_key else "configuration")

    def walk(
        value: Any,
        key: str | None = None,
        excluded: frozenset[str] = frozenset(),
    ) -> None:
        if isinstance(value, str):
            scan_string(value, key, excluded)
            return
        if isinstance(value, list):
            for item in value:
                walk(item, key, excluded)
            return
        if isinstance(value, dict):
            if key == "target":
                raw_exclude = value.get("exclude")
                exclude_target, exclude_dynamic, _, exclude_match = _split_target_block(raw_exclude)
                local_excluded = (
                    frozenset(exclude_target.get("entity_id", []))
                    if exclude_match != ENTITY_MATCH_ALL
                    else frozenset()
                )
                for dyn_values in exclude_dynamic.values():
                    for dyn_val in dyn_values:
                        scan_string(dyn_val, None)
                for child_key, child in value.items():
                    if str(child_key) == "exclude":
                        continue
                    if str(child_key) == "entity_id" and exclude_match == ENTITY_MATCH_ALL:
                        for raw_item in _as_strings(child):
                            if _is_template(raw_item):
                                scan_string(raw_item, "entity_id")
                        continue
                    walk(child, str(child_key), local_excluded)
                return
            for child_key, child in value.items():
                walk(child, str(child_key), excluded)

    walk(_runtime_config(config))
    for target in iter_target_uses(config):
        if target.exclude_entity_match == ENTITY_MATCH_ALL:
            continue
        excluded_entities = set(target.exclude_target.get("entity_id", []))
        for entity_id in target.target.get("entity_id", []):
            if entity_id not in excluded_entities:
                add(entity_id, f"{target.kind}_target")
    return references

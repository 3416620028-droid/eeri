#!/usr/bin/env python3
"""Initialize an honest partial result and validate the runtime case contract.

This helper handles common field mappings and a documented JSON Schema subset
without imposing a replacement answer schema. Unsupported Schema composition is
reported explicitly; the case's original fields always take precedence.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


STATUS_ALIASES = ("status", "run_status", "运行状态")
SOURCE_ALIASES = ("sources", "evidence", "source_locations", "evidence_sources", "证据", "来源")
UNCERTAINTY_ALIASES = ("uncertainty", "uncertainties", "limitations", "不确定性", "限制")
CHANGE_ALIASES = ("change_records", "changes", "revision_history", "修改记录")
RESERVED_CONTRACT_KEYS = {
    "description",
    "instructions",
    "title",
    "type",
    "$schema",
    "additionalProperties",
}
SCHEMA_MARKERS = {
    "properties",
    "required",
    "$schema",
    "$defs",
    "definitions",
    "$ref",
    "allOf",
    "anyOf",
    "oneOf",
    "items",
    "enum",
    "additionalProperties",
}
UNSUPPORTED_SCHEMA_KEYS = {"$ref", "allOf", "anyOf", "oneOf", "not", "if", "then", "else", "dependentSchemas"}
JSON_TYPES = {"object", "array", "string", "number", "integer", "boolean", "null"}


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def find_contract(case: dict[str, Any]) -> Any:
    if "output_contract" in case:
        return case["output_contract"]
    for parent_key in ("task", "spec", "input", "requirements"):
        parent = case.get(parent_key)
        if isinstance(parent, dict) and "output_contract" in parent:
            return parent["output_contract"]
    return None


def is_json_schema(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    if "fields" in value:
        return False
    if any(key in value for key in SCHEMA_MARKERS):
        return True
    kind = value.get("type")
    valid_kind = isinstance(kind, str) and kind in JSON_TYPES
    valid_kind = valid_kind or (
        isinstance(kind, list) and bool(kind) and all(item in JSON_TYPES for item in kind)
    )
    return valid_kind and set(value) <= RESERVED_CONTRACT_KEYS | {"required", "minItems", "minLength"}


def field_name(item: Any) -> str | None:
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        for key in ("name", "field", "key", "id"):
            value = item.get(key)
            if isinstance(value, str) and value:
                return value
    return None


def expected_fields(contract: Any) -> list[str]:
    if isinstance(contract, list):
        return [name for name in (field_name(item) for item in contract) if name]
    if not isinstance(contract, dict):
        return []
    if isinstance(contract.get("fields"), (list, dict)):
        return expected_fields(contract["fields"])
    if isinstance(contract.get("properties"), dict):
        properties = contract["properties"]
        required = contract.get("required")
        if isinstance(required, list) and all(isinstance(item, str) for item in required):
            return list(dict.fromkeys(required + list(properties)))
        return list(properties)
    if isinstance(contract.get("required"), list) and all(
        isinstance(item, str) for item in contract["required"]
    ):
        return list(contract["required"])
    if is_json_schema(contract):
        return []
    # Simple mapping form: {"answer": "...", "sources": "..."}.
    if contract:
        metadata = {"description", "instructions", "title", "$schema"}
        return [key for key in contract if key not in metadata]
    return []


def required_fields(contract: Any) -> list[str]:
    """Fields that must be present; JSON Schema optional properties may be omitted."""
    if isinstance(contract, dict) and is_json_schema(contract):
        required = contract.get("required", [])
        if isinstance(required, list):
            return [item for item in required if isinstance(item, str)]
        return []
    return expected_fields(contract)


def spec_for_field(contract: Any, name: str) -> Any:
    if isinstance(contract, dict):
        if isinstance(contract.get("properties"), dict):
            return contract["properties"].get(name)
        if isinstance(contract.get("fields"), dict):
            return contract["fields"].get(name)
        if isinstance(contract.get("fields"), list):
            for item in contract["fields"]:
                if field_name(item) == name:
                    return item
        return contract.get(name)
    if isinstance(contract, list):
        for item in contract:
            if field_name(item) == name:
                return item
    return None


def unsupported_schema_locations(value: Any, path: str = "output_contract") -> list[str]:
    locations: list[str] = []
    if isinstance(value, dict):
        for key in UNSUPPORTED_SCHEMA_KEYS:
            if key in value:
                locations.append(f"{path}.{key}")
        for key, item in value.items():
            if key in {"properties", "$defs", "definitions"} and isinstance(item, dict):
                for child_name, child in item.items():
                    locations.extend(unsupported_schema_locations(child, f"{path}.{key}.{child_name}"))
            elif key == "items" or isinstance(item, dict) and key in {"additionalProperties"}:
                locations.extend(unsupported_schema_locations(item, f"{path}.{key}"))
            elif key == "fields" and isinstance(item, (dict, list)):
                locations.extend(unsupported_schema_locations(item, f"{path}.fields"))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            locations.extend(unsupported_schema_locations(item, f"{path}[{index}]"))
    return locations


def skeleton_for(spec: Any) -> Any:
    if isinstance(spec, dict):
        if isinstance(spec.get("properties"), dict):
            return {key: skeleton_for(value) for key, value in spec["properties"].items()}
        if isinstance(spec.get("fields"), (dict, list)):
            return {
                name: skeleton_for(spec_for_field(spec["fields"], name))
                for name in expected_fields(spec["fields"])
            }
        kind = spec.get("type")
        kinds = kind if isinstance(kind, list) else [kind]
        if "object" in kinds:
            return {}
        if "array" in kinds:
            return []
    # Null is an explicit incomplete placeholder, not a fabricated value.
    return None


def case_identifier(case: dict[str, Any]) -> Any:
    for key in ("case_id", "id"):
        if key in case:
            return case[key]
    for parent_key in ("task", "spec", "input"):
        parent = case.get(parent_key)
        if isinstance(parent, dict):
            for key in ("case_id", "id"):
                if key in parent:
                    return parent[key]
    return None


def _find_key(data: dict[str, Any], aliases: tuple[str, ...]) -> str | None:
    return next((key for key in aliases if key in data), None)


def initialize(case_path: Path, output_path: Path, force: bool = False) -> dict[str, Any]:
    case = load_json(case_path)
    if not isinstance(case, dict):
        raise ValueError("case.json must contain a JSON object")
    if output_path.exists() and not force:
        raise ValueError(f"Refusing to overwrite existing {output_path}; use --force only after checking it")
    contract = find_contract(case)
    unsupported = unsupported_schema_locations(contract)
    if unsupported:
        raise ValueError(
            "Unsupported Schema composition requires manual contract handling: " + ", ".join(unsupported)
        )
    fields = expected_fields(contract)
    result = {name: skeleton_for(spec_for_field(contract, name)) for name in fields}
    identifier = case_identifier(case)
    if identifier is None:
        raise ValueError("No case_id or id was found in case.json")
    result["case_id"] = identifier
    allow_extra = not (isinstance(contract, dict) and contract.get("additionalProperties") is False)
    if not allow_extra:
        runtime_groups = {
            "case_id": ("case_id",),
            "status": STATUS_ALIASES,
            "sources": SOURCE_ALIASES,
            "uncertainty": UNCERTAINTY_ALIASES,
            "change_records": CHANGE_ALIASES,
        }
        missing_runtime = [
            label for label, aliases in runtime_groups.items() if not any(alias in fields for alias in aliases)
        ]
        if missing_runtime:
            raise ValueError(
                "Closed output_contract (additionalProperties=false) omits runtime-required fields: "
                + ", ".join(missing_runtime)
                + "; resolve the contract conflict explicitly instead of generating an invalid result"
            )

    def ensure_runtime_field(aliases: tuple[str, ...], value: Any) -> None:
        existing = _find_key(result, aliases)
        if existing:
            if result[existing] is None or result[existing] == "" or result[existing] == []:
                result[existing] = value
            return
        name = aliases[0]
        if allow_extra or name in fields:
            result[name] = value

    ensure_runtime_field(STATUS_ALIASES, "partial")
    ensure_runtime_field(SOURCE_ALIASES, [])
    ensure_runtime_field(
        UNCERTAINTY_ALIASES,
        ["Initialized before reading the source PDF; all fields remain incomplete."],
    )
    ensure_runtime_field(
        CHANGE_ALIASES,
        [{"action": "initialize_partial_result", "detail": "Created from the original output_contract; no answer asserted."}],
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def _exact_placeholder(value: Any) -> bool:
    return isinstance(value, str) and value.strip().upper() in {
        "TODO",
        "TBD",
        "PLACEHOLDER",
        "FILL ME",
        "待填写",
        "待补充",
    }


def _allows_null(spec: Any) -> bool:
    return isinstance(spec, dict) and (
        spec.get("type") == "null"
        or isinstance(spec.get("type"), list) and "null" in spec["type"]
        or isinstance(spec.get("enum"), list) and None in spec["enum"]
    )


def _type_matches(value: Any, kind: str) -> bool:
    if kind == "object":
        return isinstance(value, dict)
    if kind == "array":
        return isinstance(value, list)
    if kind == "string":
        return isinstance(value, str)
    if kind == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "null":
        return value is None
    return True


def validate_schema(
    value: Any,
    spec: Any,
    path: str,
    errors: list[str],
    warnings: list[str],
) -> None:
    """Validate types, required/properties, items, enum and additionalProperties."""
    if not isinstance(spec, dict):
        return
    for key in sorted(UNSUPPORTED_SCHEMA_KEYS & set(spec)):
        warnings.append(f"Unsupported Schema keyword {key} at {path}; that branch was not validated")
    kind = spec.get("type")
    kinds = kind if isinstance(kind, list) else ([kind] if isinstance(kind, str) else [])
    if kinds and not any(_type_matches(value, item) for item in kinds):
        errors.append(f"Type mismatch at {path}: expected {kinds}, got {type(value).__name__}")
        return
    if isinstance(spec.get("enum"), list) and value not in spec["enum"]:
        errors.append(f"Value outside enum at {path}")
    if isinstance(value, dict):
        required = spec.get("required", [])
        if isinstance(required, list):
            for name in required:
                if isinstance(name, str) and name not in value:
                    errors.append(f"Missing required field at {path}.{name}")
        properties = spec.get("properties", {})
        if isinstance(properties, dict):
            for name, child_spec in properties.items():
                if name in value:
                    validate_schema(value[name], child_spec, f"{path}.{name}", errors, warnings)
            additional = spec.get("additionalProperties")
            for name in value:
                if name in properties:
                    continue
                if additional is False:
                    errors.append(f"Additional field forbidden at {path}.{name}")
                elif isinstance(additional, dict):
                    validate_schema(value[name], additional, f"{path}.{name}", errors, warnings)
    if isinstance(value, list):
        if isinstance(spec.get("minItems"), int) and len(value) < spec["minItems"]:
            errors.append(f"Too few items at {path}: minimum {spec['minItems']}")
        if isinstance(spec.get("items"), dict):
            for index, item in enumerate(value):
                validate_schema(item, spec["items"], f"{path}[{index}]", errors, warnings)
    if isinstance(value, str) and isinstance(spec.get("minLength"), int):
        if len(value) < spec["minLength"]:
            errors.append(f"String too short at {path}: minimum {spec['minLength']}")


def validate(case_path: Path, result_path: Path) -> tuple[list[str], list[str]]:
    case = load_json(case_path)
    result = load_json(result_path)
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(case, dict) or not isinstance(result, dict):
        return ["case.json and result.json must both contain JSON objects"], warnings
    contract = find_contract(case)
    fields = expected_fields(contract)
    for name in required_fields(contract):
        if name not in result:
            errors.append(f"Missing original output_contract field: {name}")
        elif result[name] is None and not _allows_null(spec_for_field(contract, name)):
            errors.append(f"Uncompleted original output_contract field: {name}")
        elif _exact_placeholder(result[name]):
            errors.append(f"Uncompleted original output_contract field: {name}")
    if is_json_schema(contract):
        validate_schema(result, contract, "result", errors, warnings)
    identifier = case_identifier(case)
    if "case_id" not in result:
        errors.append("Missing top-level case_id")
    elif identifier is not None and str(result["case_id"]) != str(identifier):
        errors.append(f"case_id mismatch: expected {identifier!r}, got {result['case_id']!r}")
    status_key = _find_key(result, STATUS_ALIASES)
    status_value = result.get(status_key) if status_key else None
    status_normalized = ""
    if not isinstance(status_value, str) or not status_value.strip():
        errors.append("A non-empty status/run_status is required")
    else:
        status_normalized = status_value.strip().casefold()
    source_key = _find_key(result, SOURCE_ALIASES)
    if not source_key:
        errors.append("A sources/evidence field is required")
    elif status_normalized in {"success", "成功"} and not result[source_key]:
        errors.append("A successful result must include sources/evidence")
    if not _find_key(result, UNCERTAINTY_ALIASES):
        errors.append("An uncertainty/limitations field is required (use an empty list when none remain)")
    if not _find_key(result, CHANGE_ALIASES):
        errors.append("A change_records/revision_history field is required")

    def walk(value: Any, path: str = "result") -> None:
        if _exact_placeholder(value):
            errors.append(f"Unresolved placeholder at {path}")
        elif value is None and not is_json_schema(contract):
            errors.append(f"Unresolved null at {path}")
        elif isinstance(value, dict):
            for key, item in value.items():
                walk(item, f"{path}.{key}")
        elif isinstance(value, list):
            for index, item in enumerate(value):
                walk(item, f"{path}[{index}]")

    walk(result)
    if source_key and isinstance(result[source_key], list):
        for index, item in enumerate(result[source_key]):
            if isinstance(item, dict) and not any(
                key in item for key in ("pdf_page", "page", "line_id", "line_ids", "block_id", "bbox", "locator", "section")
            ):
                warnings.append(f"{source_key}[{index}] has no page/line/block/bbox locator")
    if not fields:
        warnings.append("No machine-readable top-level fields were extracted; manually recheck every task.md requirement")
    return errors, warnings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    inspect_parser = subparsers.add_parser("inspect", help="Show case id and exact contract fields")
    inspect_parser.add_argument("--case", required=True, type=Path)
    init_parser = subparsers.add_parser("init", help="Write an honest incomplete result skeleton")
    init_parser.add_argument("--case", required=True, type=Path)
    init_parser.add_argument("--out", required=True, type=Path)
    init_parser.add_argument("--force", action="store_true")
    validate_parser = subparsers.add_parser("validate", help="Validate a completed result")
    validate_parser.add_argument("--case", required=True, type=Path)
    validate_parser.add_argument("--result", required=True, type=Path)
    args = parser.parse_args()
    try:
        if args.command == "inspect":
            case = load_json(args.case)
            if not isinstance(case, dict):
                raise ValueError("case.json must contain a JSON object")
            contract = find_contract(case)
            print(
                json.dumps(
                    {
                        "case_id": case_identifier(case),
                        "output_contract": contract,
                        "expected_top_level_fields": expected_fields(contract),
                        "unsupported_schema_locations": unsupported_schema_locations(contract),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        if args.command == "init":
            result = initialize(args.case, args.out, args.force)
            print(json.dumps({"status": "partial_initialized", "fields": list(result)}, ensure_ascii=False))
            return 0
        errors, warnings = validate(args.case, args.result)
        print(json.dumps({"valid": not errors, "errors": errors, "warnings": warnings}, ensure_ascii=False, indent=2))
        return 0 if not errors else 1
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"valid": False, "errors": [str(exc)]}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Offline hashing for the gateway's restricted amw-action-json-v1 profile."""

from __future__ import annotations

import hashlib
import json
import math
from copy import deepcopy
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ActionToolBinding:
    """Trusted deployment metadata for one configured action tool.

    Obtain these values from the deployment's configured binding. The gateway
    independently derives its binding when issuing and evaluating a permit.
    ``deployment_authority`` is represented through ``upstream_binding_hash``
    in the action digest, not as a separate payload field.
    """

    deployment_authority: str
    public_tool_id: str
    upstream_binding_hash: str
    schema_id: str
    schema_version: str
    input_schema: dict[str, Any]


def _require_json(value: Any) -> None:
    kind = type(value)
    if value is None or kind in (str, int, bool):
        return
    if kind is float and math.isfinite(value):
        return
    if kind is list:
        for item in value:
            _require_json(item)
        return
    if kind is dict and all(type(key) is str for key in value):
        for item in value.values():
            _require_json(item)
        return
    raise ValueError("action_arguments_must_be_strict_json")


_TYPES = {
    "object": (dict,),
    "array": (list,),
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "null": (type(None),),
}
_COMMON_KEYWORDS = {"type", "default", "enum", "const", "title", "description"}
_LENGTH_BOUNDS = {"minItems", "maxItems", "minLength", "maxLength"}
_NUMBER_BOUNDS = {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"}
_KIND_KEYWORDS = {
    "object": {"properties", "required", "additionalProperties"},
    "array": {"items", "minItems", "maxItems"},
    "string": {"minLength", "maxLength"},
    "number": _NUMBER_BOUNDS,
    "integer": _NUMBER_BOUNDS,
    "boolean": set(),
    "null": set(),
}


def _require_schema(schema: dict[str, Any]) -> None:
    _require_json(schema)
    kind = schema.get("type")
    if not isinstance(kind, str) or kind not in _TYPES:
        raise ValueError("unsupported_action_schema")
    if kind == "object":
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        if (
            type(properties) is not dict
            or type(required) is not list
            or any(type(name) is not str or name not in properties for name in required)
        ):
            raise ValueError("invalid_action_schema")
        if type(schema.get("additionalProperties", False)) is not bool:
            raise ValueError("unsupported_action_schema")
        for child in properties.values():
            if type(child) is not dict:
                raise ValueError("invalid_action_schema")
            _require_schema(child)
    if kind == "array":
        if type(schema.get("items")) is not dict:
            raise ValueError("invalid_action_schema")
        _require_schema(schema["items"])
    if schema.keys() - (_COMMON_KEYWORDS | _KIND_KEYWORDS[kind]):
        raise ValueError("unsupported_action_schema")
    for name in schema.keys() & _LENGTH_BOUNDS:
        if type(schema[name]) is not int or schema[name] < 0:
            raise ValueError("invalid_action_schema")
    for name in schema.keys() & _NUMBER_BOUNDS:
        if type(schema[name]) not in (int, float):
            raise ValueError("invalid_action_schema")
    if "enum" in schema and (type(schema["enum"]) is not list or not schema["enum"]):
        raise ValueError("invalid_action_schema")
    if "default" in schema:
        _normalize(schema, deepcopy(schema["default"]))


def _json_identity(value: Any) -> str:
    # This profile deliberately preserves JSON numeric spelling (1 versus 1.0).
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _normalize(schema: dict[str, Any], value: Any) -> Any:
    kind = schema["type"]
    if type(value) not in _TYPES[kind]:
        raise ValueError("action_argument_type_mismatch")
    if kind == "object":
        properties = schema.get("properties", {})
        if not schema.get("additionalProperties", False) and value.keys() - properties.keys():
            raise ValueError("action_argument_unknown_property")
        value = dict(value)
        for name, child_schema in properties.items():
            if name not in value and "default" in child_schema:
                value[name] = deepcopy(child_schema["default"])
        if set(schema.get("required", [])) - value.keys():
            raise ValueError("action_argument_required")
        for name in value.keys() & properties.keys():
            value[name] = _normalize(properties[name], value[name])
    elif kind == "array":
        value = [_normalize(schema["items"], item) for item in value]
    for name in schema.keys() & (_NUMBER_BOUNDS | _LENGTH_BOUNDS):
        actual = len(value) if name in _LENGTH_BOUNDS else value
        bound = schema[name]
        if name == "exclusiveMinimum":
            valid = actual > bound
        elif name == "exclusiveMaximum":
            valid = actual < bound
        elif name.startswith("min"):
            valid = actual >= bound
        else:
            valid = actual <= bound
        if not valid:
            raise ValueError("action_argument_constraint")
    if "const" in schema and _json_identity(value) != _json_identity(schema["const"]):
        raise ValueError("action_argument_const")
    if "enum" in schema and all(
        _json_identity(value) != _json_identity(option) for option in schema["enum"]
    ):
        raise ValueError("action_argument_enum")
    return value


def action_payload_hash(
    binding: ActionToolBinding, wallet_id: str, arguments: dict[str, Any]
) -> str:
    """Return the SHA-256 action digest using amw-action-json-v1.

    Applies the configured schema's defaults and validates its restricted JSON
    profile without changing the input. This is not RFC 8785 canonicalization.
    Invalid arguments or an unsupported schema raise ``ValueError``. This
    offline calculation neither verifies a permit signature nor grants access.
    """
    _require_json(arguments)
    if (
        type(arguments) is not dict
        or type(binding.input_schema) is not dict
        or binding.input_schema.get("type") != "object"
    ):
        raise ValueError("action_arguments_must_be_object")
    metadata = {
        "subject_wallet_id": wallet_id,
        "public_tool_id": binding.public_tool_id,
        "upstream_binding_hash": binding.upstream_binding_hash,
        "schema_id": binding.schema_id,
        "schema_version": binding.schema_version,
    }
    if any(type(value) is not str or not value for value in metadata.values()):
        raise ValueError("invalid_action_binding")
    _require_schema(binding.input_schema)
    normalized = _normalize(binding.input_schema, arguments)
    _require_json(normalized)
    payload = {
        **metadata,
        "action_contract_version": 1,
        "canonicalization": "amw-action-json-v1",
        "arguments": normalized,
    }
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()

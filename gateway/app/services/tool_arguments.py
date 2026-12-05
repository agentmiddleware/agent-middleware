"""Check tool-call arguments against the tool's advertised ``inputSchema``.

The check runs before any debit, so a wrong type or an unknown property is a
client error with no money movement instead of a tool failure that is charged
and then refunded.

Two rules keep it safe to run on the request path:

* The answer never carries caller text. A violation names a path made of
  property names the schema itself declares and the JSON Schema keyword that
  failed. It never names the offending value, an unknown property, or a key
  under an open map.
* A schema that cannot be used is not the caller's fault. If the stored schema
  is not valid JSON Schema, points outside itself, or makes the validator
  raise, the check is skipped and the call proceeds as it did before.
"""

from __future__ import annotations

import json
import logging
from itertools import islice
from typing import Any

from jsonschema import Draft202012Validator

logger = logging.getLogger(__name__)

#: Most violations reported for one call.
MAX_VIOLATIONS = 10
#: Most validator errors read for one call, before deduplication.
_MAX_ERRORS_READ = 200
#: Most compiled validators kept. Tools are registered and removed at runtime,
#: so the cache is keyed by schema content and simply reset when it is full.
_MAX_CACHED_VALIDATORS = 512
#: Most ``$ref`` hops followed while building a path.
_MAX_REFERENCE_HOPS = 8
_REFERENCE_KEYWORDS = ("$ref", "$dynamicRef")
#: Keyword reported for a boolean ``False`` subschema, which has no keyword
#: of its own in JSON Schema but forbids every value at that location.
_FALSE_SCHEMA_KEYWORD = "falseSchema"

_validators: dict[str, Draft202012Validator | None] = {}


def _points_outside_itself(node: Any) -> bool:
    """True when the schema holds a reference that is not a local fragment.

    The validator would fetch a remote reference over the network. No stored
    schema may cause a request from the gateway, so such a schema is treated
    as unusable.
    """
    if isinstance(node, dict):
        for keyword in _REFERENCE_KEYWORDS:
            target = node.get(keyword)
            if isinstance(target, str) and not target.startswith("#"):
                return True
        return any(_points_outside_itself(value) for value in node.values())
    if isinstance(node, list):
        return any(_points_outside_itself(item) for item in node)
    return False


def _validator_for(schema: dict[str, Any]) -> Draft202012Validator | None:
    """Compiled validator for ``schema``, or ``None`` when it is unusable."""
    try:
        cache_key = json.dumps(schema, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):
        return None
    if cache_key in _validators:
        return _validators[cache_key]
    validator: Draft202012Validator | None = None
    try:
        if _points_outside_itself(schema):
            logger.warning("tool_input_schema_unusable reason=external_reference")
        else:
            Draft202012Validator.check_schema(schema)
            validator = Draft202012Validator(schema)
    except Exception as exc:
        logger.warning(
            "tool_input_schema_unusable reason=invalid_schema class=%s",
            type(exc).__name__,
        )
    if len(_validators) >= _MAX_CACHED_VALIDATORS:
        _validators.clear()
    _validators[cache_key] = validator
    return validator


def _resolve(root: dict[str, Any], node: Any) -> Any:
    """Follow local ``$ref`` fragments from ``node``; ``None`` when unresolved."""
    for _ in range(_MAX_REFERENCE_HOPS):
        if not isinstance(node, dict):
            return None
        target = node.get("$ref")
        if not isinstance(target, str):
            return node
        if not target.startswith("#/"):
            return None
        resolved: Any = root
        for token in target[2:].split("/"):
            token = token.replace("~1", "/").replace("~0", "~")
            if not isinstance(resolved, dict) or token not in resolved:
                return None
            resolved = resolved[token]
        node = resolved
    return None


def _path(schema: dict[str, Any], segments: Any) -> tuple[str, bool]:
    """Dotted path rooted at ``arguments``, built from schema-declared names.

    A property name is added only when the schema declares it under
    ``properties`` at that level. A key under an open map
    (additional or pattern properties) is caller text, however
    plain it looks, so the path stops at its parent. An array index is added
    only under a single ``items`` schema.

    The second value is False when the path stopped short of the failing
    location; the path then names the last schema-declared parent.
    """
    path = "arguments"
    node = _resolve(schema, schema)
    for segment in segments:
        if node is None:
            return path, False
        if isinstance(segment, str):
            declared = node.get("properties")
            if not isinstance(declared, dict) or segment not in declared:
                return path, False
            path += f".{segment}"
            node = _resolve(schema, declared[segment])
        elif isinstance(segment, int) and not isinstance(segment, bool):
            items = node.get("items")
            if not isinstance(items, dict):
                return path, False
            path += f"[{segment}]"
            node = _resolve(schema, items)
        else:
            return path, False
    return path, True


def argument_violations(
    schema: dict[str, Any], arguments: dict[str, Any]
) -> list[dict[str, str]]:
    """Violations of ``schema`` in ``arguments``; empty when they match.

    Each entry is ``{"path": ..., "keyword": ...}``. A missing required
    property is named by its own path. An unknown property is reported at its
    parent, without its name. ``arguments`` is never changed.
    """
    validator = _validator_for(schema)
    if validator is None:
        return []
    found: set[tuple[str, str]] = set()
    try:
        for error in islice(validator.iter_errors(arguments), _MAX_ERRORS_READ):
            # A boolean ``False`` subschema yields no validator keyword
            # (``error.validator`` is ``None``); report the defined
            # false-schema keyword instead of the string ``"None"``.
            keyword = (
                str(error.validator)
                if error.validator is not None
                else _FALSE_SCHEMA_KEYWORD
            )
            base, complete = _path(schema, error.absolute_path)
            if complete and keyword == "required" and isinstance(error.instance, dict):
                declared = error.validator_value
                missing = [
                    name
                    for name in (declared if isinstance(declared, list) else [])
                    if isinstance(name, str) and name not in error.instance
                ]
                for name in missing:
                    found.add((f"{base}.{name}", keyword))
                if missing:
                    continue
            found.add((base, keyword))
    except Exception as exc:
        logger.warning(
            "tool_input_schema_unusable reason=validation_raised class=%s",
            type(exc).__name__,
        )
        return []
    return [
        {"path": path, "keyword": keyword}
        for path, keyword in sorted(found)[:MAX_VIOLATIONS]
    ]

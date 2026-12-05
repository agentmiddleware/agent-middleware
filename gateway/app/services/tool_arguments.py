"""Check tool-call arguments against the tool's advertised ``inputSchema``.

The check runs before any debit, so a wrong type or an unknown property is a
client error with no money movement instead of a tool failure that is charged
and then refunded.

Two rules keep it safe to run on the request path:

* The answer never carries caller text. A violation names a path made of
  schema-declared property names and the JSON Schema keyword that failed. It
  never names the offending value or an unknown property.
* A schema that cannot be used is not the caller's fault. If the stored schema
  is not valid JSON Schema, points outside itself, or makes the validator
  raise, the check is skipped and the call proceeds as it did before.
"""

from __future__ import annotations

import json
import logging
import re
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
_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_REFERENCE_KEYWORDS = ("$ref", "$dynamicRef")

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


def _declared_path(schema: Any, segments: Any) -> tuple[str, bool]:
    """Dotted path rooted at ``arguments``, and whether it reached the end.

    The schema is walked alongside the instance path. A property name is
    added only when the schema node at that position declares it under
    ``properties``. Any other key (one admitted by ``additionalProperties``,
    ``patternProperties`` or ``unevaluatedProperties``, or one reached through
    a reference or a combinator) may be caller text however it is spelled, so
    the path stops at its parent. An array index is a position, not text.
    """
    path = "arguments"
    node = schema
    for segment in segments:
        if isinstance(segment, bool) or not isinstance(node, dict):
            return path, False
        if isinstance(segment, int):
            path += f"[{segment}]"
            node = node.get("items")
            continue
        declared = node.get("properties")
        if not (
            isinstance(segment, str)
            and isinstance(declared, dict)
            and segment in declared
            and _SAFE_SEGMENT.fullmatch(segment)
        ):
            return path, False
        path += f".{segment}"
        node = declared[segment]
    return path, True


def argument_violations(
    schema: dict[str, Any], arguments: dict[str, Any]
) -> list[dict[str, str]]:
    """Violations of ``schema`` in ``arguments``; empty when they match.

    Each entry is ``{"path": ..., "keyword": ...}``. A missing required
    property is named by its own path. An unknown property, and anything
    beneath a key the schema does not declare by name, is reported at the
    nearest declared parent. ``arguments`` is never changed.
    """
    validator = _validator_for(schema)
    if validator is None:
        return []
    found: set[tuple[str, str]] = set()
    try:
        for error in islice(validator.iter_errors(arguments), _MAX_ERRORS_READ):
            keyword = str(error.validator)
            base, complete = _declared_path(schema, error.absolute_path)
            # A missing name comes from the schema's own ``required`` list.
            # It is attached only to a complete path: after a path that was
            # cut short it would name the wrong object.
            if keyword == "required" and complete and isinstance(error.instance, dict):
                declared = error.validator_value
                missing = [
                    name
                    for name in (declared if isinstance(declared, list) else [])
                    if isinstance(name, str)
                    and name not in error.instance
                    and _SAFE_SEGMENT.fullmatch(name)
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

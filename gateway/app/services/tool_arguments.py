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
from urllib.parse import unquote

from jsonschema import Draft202012Validator

logger = logging.getLogger(__name__)

#: Most violations reported for one call.
MAX_VIOLATIONS = 10
#: Most validator errors read for one call, before deduplication.
_MAX_ERRORS_READ = 200
#: Most compiled validators kept. Tools are registered and removed at runtime,
#: so the cache is keyed by schema content and simply reset when it is full.
_MAX_CACHED_VALIDATORS = 512
#: Deepest nesting of arguments that is validated. Deeper arguments are refused
#: with the gateway-defined keyword ``maxDepth``, because the validator
#: recurses once per level and would otherwise raise ``RecursionError``.
MAX_ARGUMENT_DEPTH = 64
#: Limits that apply only when the schema holds a keyword whose cost grows
#: with the size of the input (``uniqueItems``).
#: Arguments over a limit are refused with the keyword ``maxSize``.
MAX_COSTLY_NODES = 5_000
MAX_COSTLY_STRING = 16_384
_COSTLY_KEYWORDS = frozenset({"uniqueItems"})
#: Keywords that run a regular expression. Python's engine can backtrack for
#: seconds on a short input, holds the interpreter while it does, and cannot
#: be interrupted, so the gateway does not evaluate them on the request path.
#: A schema that holds one is not checked here; the tool still validates its
#: own input, as it did before this check existed.
_REGEX_KEYWORDS = frozenset({"pattern", "patternProperties"})
#: References the walk cannot resolve to a location in the same document.
_UNFOLLOWABLE_REFERENCES = frozenset({"$dynamicRef", "$recursiveRef"})
_UNRESOLVED = object()
#: Keywords whose value is one subschema.
_SUBSCHEMA_KEYWORDS = frozenset(
    {
        "additionalProperties",
        "items",
        "contains",
        "propertyNames",
        "if",
        "then",
        "else",
        "not",
        "unevaluatedItems",
        "unevaluatedProperties",
        "contentSchema",
    }
)
#: Keywords whose value is a list of subschemas.
_SUBSCHEMA_LIST_KEYWORDS = frozenset({"allOf", "anyOf", "oneOf", "prefixItems"})
#: Keywords whose value maps a name to a subschema. The names are not keywords.
_NAMED_SCHEMA_KEYWORDS = frozenset(
    {
        "properties",
        "patternProperties",
        "$defs",
        "definitions",
        "dependentSchemas",
        "dependencies",
    }
)
#: Most ``$ref`` hops followed while building a path.
_MAX_REFERENCE_HOPS = 8
_REFERENCE_KEYWORDS = ("$ref", "$dynamicRef")
#: Keyword reported for a boolean ``False`` subschema, which has no keyword
#: of its own in JSON Schema but forbids every value at that location.
_FALSE_SCHEMA_KEYWORD = "falseSchema"

_validators: dict[str, Draft202012Validator | None] = {}
_costly: dict[str, bool] = {}


def _every_key(schema: Any) -> set[str]:
    """Every key anywhere in ``schema``, data positions included.

    The conservative answer when a reference cannot be followed: it can name a
    keyword that is only a name or an example, which at worst skips a check,
    and it cannot miss one the validator would run.
    """
    found: set[str] = set()
    stack: list[Any] = [schema]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            found.update(key for key in node if isinstance(key, str))
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return found


def _pointer(root: Any, reference: str) -> Any:
    """The node a local ``#/...`` reference names, or ``_UNRESOLVED``."""
    if not reference.startswith("#/"):
        return _UNRESOLVED
    node = root
    for token in reference[2:].split("/"):
        token = unquote(token).replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and token in node:
            node = node[token]
        elif isinstance(node, list) and token.isdigit() and int(token) < len(node):
            node = node[int(token)]
        else:
            return _UNRESOLVED
    return node


def _keywords_used(schema: Any) -> set[str]:
    """Keywords that the validator can run for ``schema``.

    Only keywords that hold subschemas are followed. A property named
    ``pattern`` is a name, not a keyword, and so is anything inside ``enum``,
    ``const``, ``default``, ``example``, ``examples`` or an extension keyword:
    their values are data, however they are spelled. ``uniqueItems`` counts
    only when it is true.

    A local ``$ref`` is followed to where it points, because the validator
    runs whatever it names, even inside an extension keyword. A reference that
    is not a plain pointer (``#name``, ``$dynamicRef``, ``$recursiveRef``)
    cannot be followed here, so every key counts. An iterative walk, so a
    deeply nested schema cannot exhaust the stack.
    """
    found: set[str] = set()
    stack: list[Any] = [schema]
    seen: set[int] = set()
    while stack:
        node = stack.pop()
        if not isinstance(node, dict) or id(node) in seen:
            continue
        seen.add(id(node))
        for key, value in node.items():
            if key == "uniqueItems" and value is not True:
                continue
            found.add(key)
            if key in _UNFOLLOWABLE_REFERENCES:
                return _every_key(schema)
            if key == "$ref":
                target = _pointer(schema, value) if isinstance(value, str) else None
                if target is _UNRESOLVED:
                    return _every_key(schema)
                stack.append(target)
            elif key in _SUBSCHEMA_KEYWORDS:
                if isinstance(value, list):
                    stack.extend(value)
                else:
                    stack.append(value)
            elif key in _SUBSCHEMA_LIST_KEYWORDS and isinstance(value, list):
                stack.extend(value)
            elif key in _NAMED_SCHEMA_KEYWORDS and isinstance(value, dict):
                stack.extend(value.values())
    return found


def _argument_limit(arguments: Any, *, costly: bool) -> str | None:
    """Keyword for the limit ``arguments`` exceeds, or ``None``.

    An iterative walk, so the scan itself cannot recurse. It stops at the
    first limit it passes.
    """
    nodes = 0
    stack: list[tuple[Any, int]] = [(arguments, 1)]
    while stack:
        value, depth = stack.pop()
        if depth > MAX_ARGUMENT_DEPTH:
            return "maxDepth"
        nodes += 1
        if costly:
            if nodes > MAX_COSTLY_NODES:
                return "maxSize"
            if isinstance(value, str) and len(value) > MAX_COSTLY_STRING:
                return "maxSize"
        if isinstance(value, dict):
            stack.extend((item, depth + 1) for item in value.values())
            if costly:
                stack.extend((key, depth + 1) for key in value)
        elif isinstance(value, list):
            stack.extend((item, depth + 1) for item in value)
    return None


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


def _is_costly(schema: dict[str, Any]) -> bool:
    """Whether ``schema`` holds a keyword whose cost grows with the input."""
    try:
        key = json.dumps(schema, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):
        return False
    if key not in _costly:
        if len(_costly) >= _MAX_CACHED_VALIDATORS:
            _costly.clear()
        _costly[key] = bool(_keywords_used(schema) & _COSTLY_KEYWORDS)
    return _costly[key]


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
        elif _keywords_used(schema) & _REGEX_KEYWORDS:
            logger.warning("tool_input_schema_unusable reason=regular_expression")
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

    Two gateway-defined keywords report input the check will not run on:
    ``maxDepth`` for arguments nested more than ``MAX_ARGUMENT_DEPTH`` levels,
    and ``maxSize`` for arguments over ``MAX_COSTLY_NODES`` values or
    ``MAX_COSTLY_STRING`` characters in a string, applied only when the schema
    has ``uniqueItems``. A schema that uses ``pattern`` or ``patternProperties``
    is not checked at all: see ``_REGEX_KEYWORDS``.
    """
    validator = _validator_for(schema)
    if validator is None:
        return []
    costly = _is_costly(schema)
    limit = _argument_limit(arguments, costly=costly)
    if limit is not None:
        # Refuse input shaped to make validation expensive, rather than skip
        # the check and let it through to the debit.
        return [{"path": "arguments", "keyword": limit}]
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
    except RecursionError:
        # Depth is bounded above, so this means the schema itself recurses
        # deeper than the interpreter allows. Fail closed.
        logger.warning("tool_input_schema_unusable reason=recursion")
        return [{"path": "arguments", "keyword": "maxDepth"}]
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

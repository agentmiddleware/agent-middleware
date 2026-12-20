"""
Legacy B2A MCP CLI & Helpers
=====================

Legacy discovery and serving helpers. Standalone generation is retired.
Use the governed POST /mcp/messages flow documented in docs/quickstart.md.

Usage:
    python -m b2a_sdk.mcp generate --output tools.json
    python -m b2a_sdk.mcp serve --transport stdio
    python -m b2a_sdk.mcp list
"""

import argparse
import asyncio
import json
import os
import sys
import uuid
from typing import Any, Literal
from urllib.parse import urlencode

import httpx

DEFAULT_API_URL = os.getenv("B2A_API_URL", "http://localhost:8000")
_PERMIT_META_KEY = "io.agentmiddleware/permit_id"
_ASCII_PRINTABLE_MIN = 32
_ASCII_PRINTABLE_MAX = 126
_UNCERTAIN_OUTCOME_HINT = (
    "The outcome is unknown; this call may already have run and charged. "
    "Verify the outcome before retrying. Supply io.agentmiddleware/idempotency_key "
    "in request _meta on future calls."
)


def _printable_ascii_idempotency_key(idempotency_key: str) -> str:
    """Return the caller's key unchanged, or raise before anything is sent.

    The gateway compares ``Idempotency-Key`` verbatim and never trims it
    (``validate_client_idempotency_key`` in gateway/app/services/idempotency.py),
    while HTTP servers drop leading and trailing header whitespace on the wire.
    Silently trimming here, or letting the wire trim, would let ``" k"`` and
    ``"k"`` alias to one key. Like the client's tool methods, this bridge
    rejects keys with leading or trailing whitespace. httpx
    encodes header values as ASCII, so anything outside printable ASCII is
    rejected too rather than failing with ``UnicodeEncodeError``.
    """
    if not isinstance(idempotency_key, str):
        raise ValueError("idempotency_key must be a string")
    if not idempotency_key.strip():
        raise ValueError("idempotency_key must not be blank")
    if idempotency_key != idempotency_key.strip():
        raise ValueError("idempotency_key must not have leading or trailing whitespace")
    if len(idempotency_key) > 128:
        raise ValueError("idempotency_key must be at most 128 characters")
    if any(
        ord(char) < _ASCII_PRINTABLE_MIN or ord(char) > _ASCII_PRINTABLE_MAX
        for char in idempotency_key
    ):
        raise ValueError("idempotency_key must be printable ASCII")
    return idempotency_key


def _gateway_server_error(response: httpx.Response, keyed: bool) -> dict[str, Any]:
    """Structured content for a gateway HTTP 5xx.

    FastMCP turns a raised exception into a bare ``ToolError`` string, which
    drops the gateway's error code and correlation id. Returning them as data
    keeps both. ``retryable`` is true only when the caller supplied an
    idempotency key. Under SEL-498, an unkeyed mutating call on POST /mcp
    gets a derived key within a bounded retry window, or is refused; explicit
    permits require a key. After the window, an identical retry can execute
    and charge again, so consequential calls need a persistent caller-owned key.
    """
    try:
        body = response.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        body = {}
    sources = [body]
    error = body.get("error")
    if isinstance(error, dict):
        sources = [error, body]
        data = error.get("data")
        if isinstance(data, dict):
            sources.insert(0, data)

    def first_str(field: str) -> str | None:
        for source in sources:
            value = source.get(field)
            if isinstance(value, str) and value:
                return value
        return None

    code = first_str("code") or "internal_error"
    correlation_id = (
        first_str("correlation_id")
        or response.headers.get("X-Correlation-ID")
        or response.headers.get("X-Request-ID")
    )
    structured: dict[str, Any] = {
        "error": code,
        "code": code,
        "message": first_str("message") or f"POST /mcp failed: HTTP {response.status_code}",
        "correlation_id": correlation_id,
        "http_status": response.status_code,
        "retryable": keyed,
    }
    if not keyed:
        structured["hint"] = _UNCERTAIN_OUTCOME_HINT
    return structured


def _gateway_response_uncertain(
    *, keyed: bool, response: httpx.Response | None = None
) -> dict[str, Any]:
    """A missing or unusable gateway response does not prove the call did not run."""
    structured: dict[str, Any] = {
        "error": "gateway_response_uncertain",
        "code": "gateway_response_uncertain",
        "message": "POST /mcp did not return a usable response.",
        "correlation_id": (
            response.headers.get("X-Correlation-ID") or response.headers.get("X-Request-ID")
            if response is not None
            else None
        ),
        "http_status": response.status_code if response is not None else None,
        "retryable": keyed,
    }
    if not keyed:
        structured["hint"] = _UNCERTAIN_OUTCOME_HINT
    return structured


def generate_manifest(
    output_path: str | None = None,
    api_url: str = DEFAULT_API_URL,
    category: str | None = None,
    *,
    api_key: str | None = None,
) -> dict[str, Any]:
    """
    Fetch the MCP tools.json manifest from the API.

    Args:
        output_path: Optional path to save the manifest
        api_url: B2A API URL
        category: Optional category filter
        api_key: Wallet credential for the configured gateway, if required

    Returns:
        The tools.json manifest
    """
    url = f"{api_url.rstrip('/')}/mcp/tools.json"
    if category:
        url = f"{url}?{urlencode({'category': category})}"

    headers = {"X-API-Key": api_key} if api_key else {}
    response = httpx.get(url, headers=headers, timeout=30.0, follow_redirects=False)
    response.raise_for_status()
    manifest = response.json()

    if output_path:
        with open(output_path, "w") as f:
            json.dump(manifest, f, indent=2)
        print(f"Manifest saved to: {output_path}")

    return manifest


def _tool_input_schema(tool: dict[str, Any]) -> dict[str, Any]:
    """Return the gateway tool's JSON Schema for its arguments.

    A supplied schema is returned as is: the gateway permits one that omits
    the root ``type``. Falls back to an open object only when the manifest
    entry carries none.
    """
    schema = tool.get("inputSchema")
    if not isinstance(schema, dict):
        schema = tool.get("input_schema")
    if not isinstance(schema, dict):
        return {"type": "object", "properties": {}}
    return schema


def _legacy_kwargs_content(schema: dict[str, Any], arguments: dict[str, Any]) -> dict | None:
    """Return the content of a pre issue #360 ``{"kwargs": {...}}`` wrapper.

    Bridges before issue #360 advertised one ``kwargs`` object. The same shape
    can also be a direct argument the tool's own schema accepts, so it counts
    as a wrapper only when the schema rejects the arguments as sent and
    accepts the wrapped object. Returns None in every other case, including a
    schema that cannot be evaluated, so the arguments are forwarded unchanged.
    """
    legacy = arguments.get("kwargs")
    if len(arguments) != 1 or not isinstance(legacy, dict):
        return None
    try:
        from jsonschema.validators import validator_for  # type: ignore[import-untyped]
        from referencing import Registry

        validator_class = validator_for(schema)
        validator_class.check_schema(schema)
        # An empty registry keeps a remote ``$ref`` from being fetched.
        validator = validator_class(schema, registry=Registry())
        if validator.is_valid(arguments) or not validator.is_valid(legacy):
            return None
    except Exception:
        return None
    return legacy


def generate_standalone_server(
    output_path: str,
    title: str = "B2A MCP Server",
    description: str = "Custom MCP server from B2A marketplace",
    services: list[dict] | None = None,
    api_url: str = DEFAULT_API_URL,
) -> None:
    """Refuse retired ungoverned code generation without discovery or file writes.

    The callable and CLI arguments remain accepted so existing callers receive
    an explicit support-boundary error. This helper never implemented the
    permit/receipt authorization loop.
    """
    raise RuntimeError(
        "Standalone MCP generation is retired; use the governed "
        "POST /mcp/messages flow in docs/quickstart.md instead."
    )


def list_tools(
    api_url: str = DEFAULT_API_URL,
    category: str | None = None,
    *,
    api_key: str | None = None,
) -> None:
    """List all available MCP tools."""
    manifest = generate_manifest(api_url=api_url, category=category, api_key=api_key)
    tools = manifest.get("tools", [])

    print()
    print(f"Available MCP Tools ({len(tools)})")
    print("=" * 60)

    for tool in tools:
        name = tool.get("name", "unknown")
        desc = tool.get("description", "No description")
        credits = tool.get("annotations", {}).get("creditsPerCall", 1.0)
        unit = tool.get("annotations", {}).get("unitName", "call")
        cat = tool.get("annotations", {}).get("category", "custom")

        print()
        print(f"  {name}")
        print(f"    Description: {desc[:60]}...")
        print(f"    Cost: {credits} credits/{unit}")
        print(f"    Category: {cat}")

    print()
    print("=" * 60)


async def invoke_service(
    service_id: str,
    input_data: dict,
    wallet_id: str,
    api_key: str,
    *,
    api_url: str = DEFAULT_API_URL,
    idempotency_key: str | None = None,
) -> dict:
    """Invoke a marketplace service over the MCP tool route.

    Sends an ``Idempotency-Key`` header: the caller key when given,
    otherwise one minted for this call. Callers that retry one logical
    invocation must reuse the key, or the retry is a second invocation.
    Reusing a key lets the server deduplicate retries.

    Raises:
        ValueError: if a supplied key is blank, padded, overlong, or contains control
            characters (nothing is sent).
    """
    from .client import AgentMiddlewareClient, _idempotency_headers

    if idempotency_key is None:
        key = uuid.uuid4().hex
    else:
        key = AgentMiddlewareClient._validate_idempotency_key(
            idempotency_key,
            reject_padding=True,
        )
    async with httpx.AsyncClient() as client:
        response = await client.post(
            f"{api_url}/mcp/tools/{service_id}/invoke",
            headers=_idempotency_headers(
                key, {"X-API-Key": api_key, "Content-Type": "application/json"}
            ),
            json={
                "name": service_id,
                "arguments": input_data,
                "mcp_context": {"wallet_id": wallet_id},
            },
            timeout=30.0,
            follow_redirects=False,
        )
        response.raise_for_status()
        return response.json()


class MissingMCPDependencyError(RuntimeError):
    """The optional MCP runtime is missing or incompatible."""


async def serve_async(
    transport: Literal["stdio", "sse"] = "stdio",
    port: int = 8001,
    api_url: str = DEFAULT_API_URL,
    legacy_result_format: bool = False,
) -> None:
    """
    Serve as an MCP server using the specified transport.

    Args:
        transport: "stdio" or "sse"
        port: Port for SSE transport
        api_url: B2A API URL
        legacy_result_format: Wrap successful gateway responses as JSON text
    """
    try:
        from mcp.server.fastmcp import Context, FastMCP
        from mcp.server.fastmcp.tools import Tool
        from mcp.server.fastmcp.utilities.func_metadata import ArgModelBase
        from mcp.types import CallToolResult, TextContent
        from pydantic import ConfigDict
    except ImportError as exc:
        raise MissingMCPDependencyError(
            'A supported MCP runtime is required. Install with pip install "amw-sdk[mcp]"'
        ) from exc

    class GatewayArguments(ArgModelBase):
        """Accept any argument object and hand it to the handler unchanged.

        The gateway validates arguments against the tool's own schema, so the
        bridge forwards them as sent instead of re-validating them against a
        Python signature.
        """

        model_config = ConfigDict(extra="allow", arbitrary_types_allowed=True)

        def model_dump_one_level(self) -> dict[str, Any]:
            return {"arguments": dict(self.model_extra or {})}

    api_url = api_url.rstrip("/")
    manifest = generate_manifest(api_url=api_url, api_key=os.getenv("B2A_API_KEY"))
    tools = manifest.get("tools", [])

    mcp = FastMCP("B2A Marketplace", port=port)

    async def call_tool(
        service_id: str,
        input_data: dict,
        api_key: str,
        idempotency_key: str | None,
        permit_id: str | None,
    ) -> Any:
        params: dict[str, Any] = {"name": service_id, "arguments": input_data}
        if permit_id is not None:
            if idempotency_key is None:
                raise ValueError("idempotency_key_required")
            params["_meta"] = {_PERMIT_META_KEY: permit_id}
        headers = {
            "X-API-Key": api_key,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if idempotency_key is not None:
            headers["Idempotency-Key"] = _printable_ascii_idempotency_key(idempotency_key)
        async with httpx.AsyncClient() as client:
            try:
                response = await client.post(
                    f"{api_url}/mcp",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": params,
                    },
                    timeout=30.0,
                    follow_redirects=False,
                )
            except httpx.RequestError:
                structured = _gateway_response_uncertain(keyed=idempotency_key is not None)
                return CallToolResult(
                    content=[TextContent(type="text", text=json.dumps(structured))],
                    isError=True,
                    structuredContent=structured,
                )
            if 400 <= response.status_code < 500:
                try:
                    body = response.json()
                except ValueError:
                    body = {"detail": response.text}
                detail = body.get("detail") if isinstance(body, dict) else body
                error = detail.get("error") if isinstance(detail, dict) else detail
                structured = dict(body) if isinstance(body, dict) else {"detail": body}
                if isinstance(error, str):
                    structured["error"] = error
                return CallToolResult(
                    content=[TextContent(type="text", text=json.dumps(structured))],
                    isError=True,
                    structuredContent=structured,
                )
            if response.status_code >= 500:
                structured = _gateway_server_error(response, keyed=idempotency_key is not None)
                return CallToolResult(
                    content=[TextContent(type="text", text=json.dumps(structured))],
                    isError=True,
                    structuredContent=structured,
                )
            if not 200 <= response.status_code < 300:
                structured = _gateway_response_uncertain(
                    keyed=idempotency_key is not None, response=response
                )
                return CallToolResult(
                    content=[TextContent(type="text", text=json.dumps(structured))],
                    isError=True,
                    structuredContent=structured,
                )
            try:
                envelope = response.json()
                if not isinstance(envelope, dict):
                    raise ValueError("gateway response must be an object")
                if "error" in envelope:
                    error = envelope["error"]
                    structured = error if isinstance(error, dict) else {"error": error}
                    return CallToolResult(
                        content=[TextContent(type="text", text=json.dumps(structured))],
                        isError=True,
                        structuredContent=structured,
                    )
                result = envelope["result"]
                return result if legacy_result_format else CallToolResult.model_validate(result)
            except (ValueError, KeyError, TypeError):
                structured = _gateway_response_uncertain(
                    keyed=idempotency_key is not None, response=response
                )
                return CallToolResult(
                    content=[TextContent(type="text", text=json.dumps(structured))],
                    isError=True,
                    structuredContent=structured,
                )

    for tool in tools:
        name = tool.get("name", "unknown")
        desc = tool.get("description", "")
        input_schema = _tool_input_schema(tool)

        def create_handler(svc_id: str, schema: dict[str, Any]):
            async def handler(ctx: Context, arguments: dict[str, Any]) -> Any:
                meta = ctx.request_context.meta
                # Read only AMW fields. An explicit null must never become
                # an absent permit on a gateway that permits automatic issuance.
                metadata = (meta.model_extra or {}) if meta is not None else {}
                idempotency_key = metadata.get("io.agentmiddleware/idempotency_key")
                permit_id = metadata.get(_PERMIT_META_KEY)
                if _PERMIT_META_KEY in metadata and (
                    not isinstance(permit_id, str) or not permit_id.strip()
                ):
                    raise ValueError("invalid_permit_reference")
                legacy = _legacy_kwargs_content(schema, arguments)
                if legacy is not None:
                    arguments = legacy
                return await call_tool(
                    service_id=svc_id,
                    input_data=arguments,
                    api_key=os.getenv("B2A_API_KEY", ""),
                    idempotency_key=idempotency_key,
                    permit_id=permit_id,
                )

            return handler

        # Advertise the gateway's own input schema and forward arguments as
        # sent. FastMCP would otherwise derive both from the handler signature.
        mcp.add_tool(create_handler(name, input_schema), name=name, description=desc)
        registered: Tool | None = mcp._tool_manager.get_tool(name)
        if registered is None:
            raise RuntimeError(f"FastMCP did not register tool {name!r}")
        registered.parameters = input_schema
        registered.fn_metadata = registered.fn_metadata.model_copy(
            update={"arg_model": GatewayArguments}
        )

    output = sys.stderr if transport == "stdio" else sys.stdout
    print(f"Starting MCP server with {len(tools)} tools...", file=output)
    print(f"Transport: {transport}", file=output)
    if transport == "sse":
        print(f"Port: {port}", file=output)
    print(file=output)
    print("Configure with:", file=output)
    print("  export B2A_API_KEY=<your-key>", file=output)
    print(f"  export B2A_API_URL={api_url}", file=output)
    print(file=output)

    if transport == "stdio":
        await mcp.run_stdio_async()
    elif transport == "sse":
        await mcp.run_sse_async()
    else:
        raise ValueError(f"Unknown transport: {transport}")


def serve(
    transport: Literal["stdio", "sse"] = "stdio",
    port: int = 8001,
    api_url: str = DEFAULT_API_URL,
    legacy_result_format: bool = False,
) -> None:
    """Sync wrapper for serve_async."""
    asyncio.run(
        serve_async(
            transport=transport,
            port=port,
            api_url=api_url,
            legacy_result_format=legacy_result_format,
        )
    )


def main() -> None:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description="B2A MCP CLI")
    subparsers = parser.add_subparsers(dest="command", help="Command to run")

    generate_parser = subparsers.add_parser("generate", help="Generate tools.json manifest")
    generate_parser.add_argument("--output", "-o", help="Output file path")
    generate_parser.add_argument("--api-url", default=DEFAULT_API_URL, help="B2A API URL")
    generate_parser.add_argument("--category", help="Category filter")

    standalone_parser = subparsers.add_parser(
        "standalone", help="Retired: use the governed MCP gateway"
    )
    standalone_parser.add_argument("--output", "-o", required=True, help="Output script path")
    standalone_parser.add_argument("--title", default="B2A MCP Server", help="Server title")
    standalone_parser.add_argument("--api-url", default=DEFAULT_API_URL, help="B2A API URL")

    list_parser = subparsers.add_parser("list", help="List available MCP tools")
    list_parser.add_argument("--api-url", default=DEFAULT_API_URL, help="B2A API URL")
    list_parser.add_argument("--category", help="Category filter")

    serve_parser = subparsers.add_parser("serve", help="Start MCP server")
    serve_parser.add_argument(
        "--transport", default="stdio", choices=["stdio", "sse"], help="Transport"
    )
    serve_parser.add_argument("--port", type=int, default=8001, help="Port for SSE")
    serve_parser.add_argument("--api-url", default=DEFAULT_API_URL, help="B2A API URL")
    serve_parser.add_argument(
        "--legacy-result-format",
        action="store_true",
        help="Wrap successful tool results as JSON text for older MCP clients",
    )

    args = parser.parse_args()

    # The read-only CLI commands used to be anonymous. Never attach an
    # ambient wallet key to a different endpoint selected for inspection.
    catalog_key = None
    if args.command in {"list", "generate"} and args.api_url.rstrip("/") == DEFAULT_API_URL.rstrip(
        "/"
    ):
        catalog_key = os.getenv("B2A_API_KEY")
    if args.command == "generate":
        manifest = generate_manifest(
            output_path=args.output,
            api_url=args.api_url,
            category=args.category,
            api_key=catalog_key,
        )
        print(f"Generated manifest with {len(manifest.get('tools', []))} tools")

    elif args.command == "standalone":
        try:
            generate_standalone_server(
                output_path=args.output,
                title=args.title,
                api_url=args.api_url,
            )
        except RuntimeError as exc:
            parser.error(str(exc))

    elif args.command == "list":
        list_tools(api_url=args.api_url, category=args.category, api_key=catalog_key)

    elif args.command == "serve":
        try:
            serve(
                transport=args.transport,
                port=args.port,
                api_url=args.api_url,
                legacy_result_format=args.legacy_result_format,
            )
        except MissingMCPDependencyError as exc:
            parser.error(str(exc))

    else:
        parser.print_help()


if __name__ == "__main__":
    main()

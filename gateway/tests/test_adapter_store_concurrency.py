"""File-backed adapters must preserve every pre-dispatch snapshot after restart."""

from __future__ import annotations

import importlib.util
import json
import os
import multiprocessing
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from amw import TransportError
from openai_b2a import B2AClient, GovernedToolRunner, JsonFileOperationKeyStore

FRAMEWORKS = ("autogen", "crewai", "langchain", "openai")


def _module(framework):
    # These modules are standalone. Loading them directly keeps the child
    # processes independent of any installed optional agent frameworks.
    source = (
        Path(__file__).resolve().parents[2]
        / f"integrations/{framework}-agent-middleware/src/{framework}_b2a/_permit_store.py"
    )
    spec = importlib.util.spec_from_file_location(framework, source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
async def snapshots(clean_database, tmp_path):
    # Capture the actual records the runner leaves after a lost permit reply.
    from app.main import app
    from tests.test_trust_helpers import provision_agent_wallet

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as raw:
        account = await provision_agent_wallet(raw)

    def drop(request):
        assert request.url.path == "/v1/permits"
        raise httpx.ReadTimeout("lost permit response", request=request)

    client = B2AClient(
        api_key=account["agent_headers"]["X-API-Key"],
        base_url="http://test",
        transport=httpx.MockTransport(drop),
    )
    store = JsonFileOperationKeyStore(tmp_path / "source.json")
    try:
        runner = GovernedToolRunner(
            client,
            wallet_id=account["agent_wallet_id"],
            run_id="concurrent",
            key_store=store,
        )
        pairs = []
        for name in ("first", "second"):
            runner.register_tool(name, description="Concurrent permit test")
            with pytest.raises(TransportError):
                await runner.run({"name": name, "call_id": name, "arguments": {}})
            operation = store.get_operation(name)
            permit = store.get_permit(operation.permit_idempotency_key)
            pairs.append((operation, permit))
        return pairs
    finally:
        await client.close()


def _writer(framework, path, pair):
    operation, permit = pair
    if framework == "openai":
        store = JsonFileOperationKeyStore(path)
        if operation.tool_call_id == "first":
            return store, lambda: store.put_operation(operation)
        return store, lambda: store.put_permit(permit)
    module = _module(framework)
    store = module.JsonFilePermitStore(path)
    request = module.request_from_record({"request": permit.request_payload})
    record = module.permit_record(request, 30)
    return store, lambda: store.put(permit.permit_idempotency_key, record)


def _put(framework, path, pair, ready, loaded):
    store, write = _writer(framework, path, pair)
    load = store._load

    def slow_read():
        data = load()
        # Force the pre-fix race: both writers would read an empty file.
        # A serialized reader times out here because the other is locked out.
        try:
            loaded.wait(timeout=0.25)
        except threading.BrokenBarrierError:
            pass
        return data

    store._load = slow_read
    ready.wait(timeout=20)
    write()


@pytest.mark.parametrize("framework", FRAMEWORKS)
@pytest.mark.parametrize("processes", [False, True], ids=["threads", "processes"])
def test_distinct_records_survive_competing_writers(
    framework, processes, snapshots, tmp_path
):
    path = tmp_path / "nested" / "store.json"
    if processes:
        ctx = multiprocessing.get_context("spawn")
        ready, loaded = ctx.Barrier(2), ctx.Barrier(2)
        children = [
            ctx.Process(target=_put, args=(framework, path, pair, ready, loaded))
            for pair in snapshots
        ]
        try:
            for child in children:
                child.start()
            for child in children:
                child.join(timeout=30)
                assert child.exitcode == 0
        finally:
            for child in children:
                if child.is_alive():
                    child.kill()
                    child.join()
    else:
        ready, loaded = threading.Barrier(2), threading.Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(_put, framework, path, pair, ready, loaded)
                for pair in snapshots
            ]
            for future in futures:
                future.result(timeout=30)
    if framework == "openai":
        store = JsonFileOperationKeyStore(path)
        first, second = snapshots[0][0], snapshots[1][1]
        assert store.get_operation(first.tool_call_id) == first
        assert store.get_permit(second.permit_idempotency_key) == second
    else:
        module = _module(framework)
        store = module.JsonFilePermitStore(path)
        for _, permit in snapshots:
            record = store.get(permit.permit_idempotency_key)
            assert record is not None
            assert (
                module.request_from_record(record).to_payload()
                == permit.request_payload
            )


@pytest.mark.parametrize("framework", FRAMEWORKS)
def test_failed_replace_leaves_snapshot_intact_and_unlocks(
    framework, snapshots, tmp_path, monkeypatch
):
    path = tmp_path / "store.json"
    _, first = _writer(framework, path, snapshots[0])
    _, second = _writer(framework, path, snapshots[1])
    first()
    original = path.read_bytes()

    def interrupt(*_):
        raise OSError("interrupted replace")

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", interrupt)
        with pytest.raises(OSError, match="interrupted replace"):
            second()
    assert path.read_bytes() == original
    assert not list(tmp_path.glob("*.tmp"))
    second()
    assert path.read_bytes() != original

    path.write_bytes(b"")
    with pytest.raises(json.JSONDecodeError):
        second()
    assert path.read_bytes() == b""


@pytest.mark.parametrize("framework", FRAMEWORKS)
def test_conflicting_first_writes_do_not_overwrite_the_saved_body(
    framework, snapshots, tmp_path
):
    path = tmp_path / "store.json"
    operation, permit = snapshots[1]
    _, first = _writer(framework, path, snapshots[1])
    first()
    original = path.read_bytes()
    changed = replace(permit, request_payload=snapshots[0][1].request_payload)
    _, conflict = _writer(framework, path, (operation, changed))
    with pytest.raises(ValueError, match="snapshot changed concurrently"):
        conflict()
    assert path.read_bytes() == original

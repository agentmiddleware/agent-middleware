"""Permit issuance must not serialize the production dispatch loop."""

import asyncio

import pytest

from slack_hub.dispatcher import Dispatcher


async def test_production_lifespan_runs_and_cancels_independent_permit_worker(hub, monkeypatch):
    # The test injects adapters and changes only the in-memory settings model.
    # No actual provider, Slack or AMW gateway request can escape.
    hub.settings.hub_env = "production"
    hub.settings.hub_run_dispatcher = True
    permit_started = asyncio.Event()
    permit_cancelled = asyncio.Event()
    dispatch_while_permit_blocked = asyncio.Event()
    stop_dispatch = asyncio.Event()

    async def blocked_permit(worker):
        try:
            permit_started.set()
            await asyncio.Future()
        finally:
            permit_cancelled.set()

    async def independent_dispatch(worker, *, process_permits=True):
        assert not process_permits
        try:
            await permit_started.wait()
            assert not permit_cancelled.is_set()
            dispatch_while_permit_blocked.set()
            await asyncio.Future()
        finally:
            stop_dispatch.set()

    monkeypatch.setattr(Dispatcher, "run_permits_once", blocked_permit)
    monkeypatch.setattr(Dispatcher, "run_once", independent_dispatch)
    async with asyncio.timeout(5):
        async with hub.app.router.lifespan_context(hub.app):
            await dispatch_while_permit_blocked.wait()
    assert permit_cancelled.is_set() and stop_dispatch.is_set()


@pytest.mark.parametrize("environment", ["production", "test"])
async def test_non_dispatcher_app_never_starts_permit_or_dispatch_worker(
    hub, monkeypatch, environment
):
    hub.settings.hub_env = environment
    hub.settings.hub_run_dispatcher = False
    calls = []

    async def unexpected(*args, **kwargs):
        calls.append("worker")

    monkeypatch.setattr(Dispatcher, "run_permits_once", unexpected)
    monkeypatch.setattr(Dispatcher, "run_once", unexpected)
    async with hub.app.router.lifespan_context(hub.app):
        await asyncio.sleep(0)
    assert not calls

"""Optional observers and independent checkpoint jobs for the gateway lifespan."""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from app.core.config import Settings
from app.services.outcome_adapters import (
    register_stripe_test_observers,
    unregister_read_back,
)

logger = logging.getLogger(__name__)


async def _periodic(name: str, sweep: Callable[[], Awaitable[int]]) -> None:
    while True:
        try:
            count = await sweep()
            if count:
                logger.info("pilot sweep %s processed %s", name, count)
        except Exception as exc:
            # Never log provider URLs, observations or credentials.
            logger.warning("pilot sweep %s failed (%s)", name, type(exc).__name__)
        await asyncio.sleep(60)


@asynccontextmanager
async def pilot_workers(settings: Settings) -> AsyncIterator[None]:
    tasks: list[asyncio.Task[None]] = []
    tools: list[str] = []
    wallet_id = settings.OUTCOME_STRIPE_TEST_WALLET_ID
    try:
        if settings.OUTCOMES_ENABLED:
            from app.services.outcomes import reconcile_outcomes

            if settings.OUTCOME_STRIPE_TEST_KEY is not None:
                tools = register_stripe_test_observers(
                    wallet_id=wallet_id,
                    key=settings.OUTCOME_STRIPE_TEST_KEY,
                    tools=settings.OUTCOME_TOOLS,
                )
            tasks.append(asyncio.create_task(_periodic("outcomes", reconcile_outcomes)))
        if settings.TRANSPARENCY_ENABLED:
            from app.services.transparency import seal_due_batches

            tasks.append(
                asyncio.create_task(_periodic("transparency", seal_due_batches))
            )
        yield
    finally:
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for tool in tools:
            unregister_read_back(wallet_id=wallet_id, tool=tool)

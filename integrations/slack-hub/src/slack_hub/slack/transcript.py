"""Transcript posting. Slack is a side effect. Task state lives in the database."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Protocol

import httpx

# Slack documents internal and fatal errors as possibly partially successful.
# Allow a retry only when Slack explicitly refused the request before posting.
_REJECTED = frozenset(
    {
        "channel_not_found",
        "invalid_auth",
        "invalid_blocks",
        "is_archived",
        "missing_scope",
        "msg_too_long",
        "no_text",
        "not_authed",
        "not_in_channel",
        "restricted_action",
        "token_revoked",
    }
)


class SlackPostRejected(RuntimeError):
    """The adapter knows this attempt did not post a message."""


class SlackRateLimited(SlackPostRejected):
    """Slack refused the post and supplied a minimum delay before retry."""

    def __init__(self, retry_after: str | None) -> None:
        super().__init__("rate limited")
        self.retry_after = (retry_after or "").strip()

    def deadline(self, now: datetime) -> datetime:
        value = self.retry_after
        if value.isascii() and value.isdecimal():
            try:
                return now + timedelta(seconds=int(value))
            except (ValueError, OverflowError):
                # Never wrap an unrepresentably large wait into an early retry.
                return datetime.max.replace(tzinfo=UTC)
        try:
            stamp = parsedate_to_datetime(value)
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=UTC)
            return max(now, stamp.astimezone(UTC))
        except (ValueError, TypeError, OverflowError):
            return now + timedelta(seconds=30)


class SlackTranscript(Protocol):
    async def post(self, *, channel_id: str, thread_ts: str | None, text: str) -> str:
        """Post text and return the Slack message ts."""


class FakeSlackTranscript:
    """Records posts in memory. Set ``fail`` to simulate Slack being down."""

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.posts: list[dict[str, str | None]] = []

    async def post(self, *, channel_id: str, thread_ts: str | None, text: str) -> str:
        if self.fail:
            raise SlackPostRejected("slack transcript unavailable")
        ts = f"1700000000.{len(self.posts):06d}"
        self.posts.append(
            {"channel_id": channel_id, "thread_ts": thread_ts, "text": text, "ts": ts}
        )
        return ts


class HttpSlackTranscript:
    """Posts through Slack's Web API. Tests inject a mock transport."""

    def __init__(
        self,
        bot_token: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._token = bot_token
        self._transport = transport

    async def post(self, *, channel_id: str, thread_ts: str | None, text: str) -> str:
        payload: dict[str, str] = {"channel": channel_id, "text": text}
        if thread_ts:
            payload["thread_ts"] = thread_ts
        try:
            async with httpx.AsyncClient(
                base_url="https://slack.com/api",
                transport=self._transport,
                timeout=10.0,
            ) as client:
                response = await client.post(
                    "/chat.postMessage",
                    headers={"Authorization": f"Bearer {self._token}"},
                    json=payload,
                )
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            raise SlackPostRejected("connection unavailable") from exc
        if response.status_code == 429:
            raise SlackRateLimited(response.headers.get("Retry-After"))
        response.raise_for_status()
        body = response.json()
        if not isinstance(body, dict) or body.get("ok") is not True:
            if isinstance(body, dict) and body.get("ok") is False:
                error = body.get("error")
                if isinstance(error, str) and error in _REJECTED:
                    raise SlackPostRejected("Slack rejected the post")
            raise RuntimeError("Slack post outcome unknown")
        ts = body.get("ts")
        if not isinstance(ts, str) or not ts:
            raise RuntimeError("slack transcript response did not include ts")
        return ts

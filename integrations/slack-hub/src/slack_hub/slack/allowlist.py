"""Team, channel, requester, and worker-bot allowlist."""

from __future__ import annotations

from slack_hub.settings import HubSettings


def team_allowed(settings: HubSettings, team_id: str | None) -> bool:
    return bool(team_id) and team_id in set(settings.hub_allowed_teams)


def channel_allowed(settings: HubSettings, channel_id: str | None, org_id: str) -> bool:
    if not channel_id:
        return False
    channel = settings.hub_allowed_channels.get(channel_id)
    if channel is None:
        return False
    return channel.slack_connect and channel.org_id == org_id


def requester_allowed(settings: HubSettings, org_id: str, user_id: str | None) -> bool:
    allowed = settings.hub_allowed_requesters.get(org_id, [])
    if "*" in allowed:
        return True
    return bool(user_id) and user_id in allowed


def bot_allowed(settings: HubSettings, channel_id: str, bot_id: str) -> bool:
    if bot_id not in settings.hub_worker_bots:
        return False
    channel = settings.hub_allowed_channels.get(channel_id)
    if channel is None:
        return False
    return bot_id in channel.bots

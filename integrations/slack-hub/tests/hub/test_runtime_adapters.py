"""Real provider delivery requires explicit configuration in every environment."""

import pytest

from slack_hub.app import build_deps
from slack_hub.settings import HubSettings


@pytest.mark.parametrize("environment", ["development", "test"])
def test_runtime_never_selects_fixture_adapters(environment, monkeypatch):
    monkeypatch.delenv("HUB_PROVIDER", raising=False)
    with pytest.raises(ValueError, match="HUB_PROVIDER"):
        build_deps(HubSettings(hub_env=environment))
    with pytest.raises(ValueError):
        HubSettings(hub_env=environment, hub_provider="fake")


@pytest.mark.parametrize(
    ("field", "invalid"),
    [
        ("grok_api_base", " "),
        ("grok_model", ""),
        ("grok_api_key", "change-me"),
        ("slack_bot_token", " "),
        ("slack_bot_token", "TEST-ONLY-token"),
    ],
)
def test_runtime_stops_before_delivery_if_an_adapter_is_unconfigured(field, invalid):
    settings = HubSettings(
        hub_env="development",
        hub_provider="grok",
        grok_api_base="https://provider.example",
        grok_model="test",
        grok_api_key="unused",
        slack_bot_token="unused",
    )
    setattr(settings, field, invalid)
    with pytest.raises(ValueError, match=field.upper()):
        build_deps(settings)

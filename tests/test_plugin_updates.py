"""The Plugin updates sensor: what the reader's AppStore plugin says is pending."""

import pytest
from homeassistant.const import CONF_WEBHOOK_ID
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.koreader.const import DOMAIN

WEBHOOK_ID = "koreader_test_id"
ENTITY_ID = "sensor.koreader_plugin_updates"

BASE = {"device_model": "Kindle Oasis", "battery_level": 87}
RESULT = {
    "plugin_updates": 2,
    "plugin_updates_checked": 5,
    "plugin_updates_failed": 0,
    "plugin_updates_at": "2026-12-06T18:00:00Z",
    "plugin_update_list": [
        {"name": "Alpha", "installed": "1.0", "available": "v1.1"},
        {"name": "Gamma"},
    ],
}


async def _setup(hass):
    assert await async_setup_component(hass, "webhook", {})
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_WEBHOOK_ID: WEBHOOK_ID})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _post(hass, hass_client_no_auth, payload):
    client = await hass_client_no_auth()
    resp = await client.post(f"/api/webhook/{WEBHOOK_ID}", json=payload)
    await hass.async_block_till_done()
    return resp


async def test_count_and_names(hass: HomeAssistant, hass_client_no_auth):
    await _setup(hass)
    resp = await _post(hass, hass_client_no_auth, {**BASE, **RESULT})
    assert resp.status == 200

    state = hass.states.get(ENTITY_ID)
    assert state.state == "2"
    assert state.attributes["plugins"] == RESULT["plugin_update_list"]
    assert state.attributes["checked"] == 5
    assert state.attributes["failed"] == 0
    assert state.attributes["checked_at"] == "2026-12-06T18:00:00Z"
    entry = er.async_get(hass).async_get(ENTITY_ID)
    assert entry.entity_category == "diagnostic"


async def test_unknown_until_the_reader_reports_it(
    hass: HomeAssistant, hass_client_no_auth
):
    """A reader without AppStore, or with upstream's plugin, never sends the count."""
    await _setup(hass)
    resp = await _post(hass, hass_client_no_auth, BASE)
    assert resp.status == 200
    state = hass.states.get(ENTITY_ID)
    assert state.state == "unknown"
    assert "plugins" not in state.attributes


async def test_goes_back_to_unknown_when_the_reader_stops_reporting(
    hass: HomeAssistant, hass_client_no_auth
):
    await _setup(hass)
    await _post(hass, hass_client_no_auth, {**BASE, **RESULT})
    await _post(hass, hass_client_no_auth, BASE)
    state = hass.states.get(ENTITY_ID)
    assert state.state == "unknown"
    assert "plugins" not in state.attributes


@pytest.mark.parametrize("empty", [[], {}, None, "absent"])
async def test_nothing_pending(hass: HomeAssistant, hass_client_no_auth, empty):
    """The plugin leaves an empty list out; Lua would send it as {}."""
    await _setup(hass)
    payload = {**BASE, "plugin_updates": 0, "plugin_updates_checked": 5}
    if empty != "absent":
        payload["plugin_update_list"] = empty
    resp = await _post(hass, hass_client_no_auth, payload)
    assert resp.status == 200
    state = hass.states.get(ENTITY_ID)
    assert state.state == "0"
    assert state.attributes["plugins"] == []
    assert state.attributes["checked_at"] is None


async def test_a_float_count_is_shown_whole(hass: HomeAssistant, hass_client_no_auth):
    await _setup(hass)
    await _post(hass, hass_client_no_auth, {**BASE, "plugin_updates": 3.0})
    assert hass.states.get(ENTITY_ID).state == "3"


async def test_unknown_keys_in_a_plugin_are_dropped_and_text_is_cut(
    hass: HomeAssistant, hass_client_no_auth
):
    await _setup(hass)
    listed = [{"name": "A" * 300, "installed": None, "homepage": "https://example.com"}]
    resp = await _post(
        hass, hass_client_no_auth, {**BASE, "plugin_updates": 1, "plugin_update_list": listed}
    )
    assert resp.status == 200
    plugins = hass.states.get(ENTITY_ID).attributes["plugins"]
    assert plugins == [{"name": "A" * 255, "installed": None}]


@pytest.mark.parametrize(
    "bad",
    [
        {"plugin_updates": "two"},
        {"plugin_updates": True},
        {"plugin_updates_failed": "none"},
        {"plugin_updates_at": 5},
        {"plugin_update_list": "Alpha"},
        {"plugin_update_list": {"name": "Alpha"}},
        {"plugin_update_list": ["Alpha"]},
        {"plugin_update_list": [{"installed": "1.0"}]},
        {"plugin_update_list": [{"name": 5}]},
        {"plugin_update_list": [{"name": "Alpha", "available": ["v1.1"]}]},
        {"plugin_update_list": [{"name": f"Plugin {i}"} for i in range(51)]},
    ],
)
async def test_malformed_result_is_refused(
    hass: HomeAssistant, hass_client_no_auth, bad
):
    await _setup(hass)
    resp = await _post(hass, hass_client_no_auth, {**BASE, **bad})
    assert resp.status == 422
    assert hass.states.get(ENTITY_ID).state == "unavailable"


async def test_result_survives_a_restart(hass: HomeAssistant, hass_client_no_auth):
    entry = await _setup(hass)
    await _post(hass, hass_client_no_auth, {**BASE, **RESULT})
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.state == "2"
    assert state.attributes["plugins"][0]["available"] == "v1.1"

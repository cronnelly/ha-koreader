"""Testa o number do frontlight: lê valor e enfileira comando."""

import pytest
from homeassistant.const import CONF_WEBHOOK_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.setup import async_setup_component

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.koreader.const import DOMAIN

WEBHOOK_ID = "koreader_test_id"


async def _setup(hass):
    assert await async_setup_component(hass, "webhook", {})
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_WEBHOOK_ID: WEBHOOK_ID})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_frontlight_reads_value(hass: HomeAssistant, hass_client_no_auth):
    await _setup(hass)
    client = await hass_client_no_auth()
    await client.post(f"/api/webhook/{WEBHOOK_ID}", json={"frontlight": 15})
    await hass.async_block_till_done()
    assert hass.states.get("number.koreader_frontlight").state == "15.0"


async def test_set_frontlight_enqueues_command(hass: HomeAssistant):
    entry = await _setup(hass)
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.koreader_frontlight", "value": 25},
        blocking=True,
    )
    assert entry.runtime_data.queue.pending == [{"type": "set_frontlight", "value": 25}]


async def test_warmth_reads_value(hass: HomeAssistant, hass_client_no_auth):
    await _setup(hass)
    client = await hass_client_no_auth()
    await client.post(f"/api/webhook/{WEBHOOK_ID}", json={"warmth": 40})
    await hass.async_block_till_done()
    assert hass.states.get("number.koreader_warmth").state == "40.0"


async def test_set_warmth_enqueues_command(hass: HomeAssistant):
    entry = await _setup(hass)
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.koreader_warmth", "value": 60},
        blocking=True,
    )
    assert entry.runtime_data.queue.pending == [{"type": "set_warmth", "value": 60}]


# The frontlight command carries the reader's own level (0-24 on a Kindle, 0-100 on
# a Kobo). A plugin that knows the top of its scale sends it as "frontlight_max".


async def test_frontlight_slider_ends_at_the_readers_own_maximum(
    hass: HomeAssistant, hass_client_no_auth
):
    entry = await _setup(hass)
    client = await hass_client_no_auth()
    resp = await client.post(
        f"/api/webhook/{WEBHOOK_ID}", json={"frontlight": 12, "frontlight_max": 24}
    )
    assert resp.status == 200
    await hass.async_block_till_done()

    state = hass.states.get("number.koreader_frontlight")
    assert state.state == "12.0"
    assert state.attributes["max"] == 24

    await hass.services.async_call(
        "number", "set_value", {"entity_id": "number.koreader_frontlight", "value": 24}, blocking=True
    )
    assert entry.runtime_data.queue.pending == [{"type": "set_frontlight", "value": 24}]


async def test_frontlight_above_the_readers_maximum_is_refused(
    hass: HomeAssistant, hass_client_no_auth
):
    """It used to be queued, and the reader set its top level without saying so."""
    entry = await _setup(hass)
    client = await hass_client_no_auth()
    await client.post(f"/api/webhook/{WEBHOOK_ID}", json={"frontlight_max": 24})
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "number", "set_value", {"entity_id": "number.koreader_frontlight", "value": 60}, blocking=True
        )
    assert entry.runtime_data.queue.pending == []


@pytest.mark.parametrize("payload", [{"frontlight": 15}, {"frontlight_max": 0}, {"frontlight_max": None}])
async def test_frontlight_slider_stays_at_100_without_a_usable_maximum(
    hass: HomeAssistant, hass_client_no_auth, payload
):
    """Upstream's plugin doesn't send the maximum."""
    await _setup(hass)
    client = await hass_client_no_auth()
    resp = await client.post(f"/api/webhook/{WEBHOOK_ID}", json=payload)
    assert resp.status == 200
    await hass.async_block_till_done()

    assert hass.states.get("number.koreader_frontlight").attributes["max"] == 100


async def test_frontlight_maximum_must_be_a_number(hass: HomeAssistant, hass_client_no_auth):
    await _setup(hass)
    client = await hass_client_no_auth()
    resp = await client.post(f"/api/webhook/{WEBHOOK_ID}", json={"frontlight_max": "24"})
    assert resp.status == 422


async def test_warmth_slider_is_always_0_to_100(hass: HomeAssistant, hass_client_no_auth):
    """KOReader's warmth is 0-100 on every device; only the intensity is native."""
    await _setup(hass)
    client = await hass_client_no_auth()
    await client.post(f"/api/webhook/{WEBHOOK_ID}", json={"warmth": 40, "frontlight_max": 24})
    await hass.async_block_till_done()

    assert hass.states.get("number.koreader_warmth").attributes["max"] == 100

"""Testa o serviço koreader.show_message."""

from homeassistant.const import CONF_WEBHOOK_ID
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from pytest_homeassistant_custom_component.common import MockConfigEntry

import pytest

from homeassistant.exceptions import ServiceValidationError

from custom_components.koreader.const import (
    DOMAIN,
    SERVICE_GO_TO_PAGE,
    SERVICE_GO_TO_PERCENTAGE,
    SERVICE_SHOW_MESSAGE,
)

WEBHOOK_ID = "koreader_test_id"


async def _setup(hass):
    assert await async_setup_component(hass, "webhook", {})
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_WEBHOOK_ID: WEBHOOK_ID})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_show_message_enqueues(hass: HomeAssistant):
    entry = await _setup(hass)
    assert hass.services.has_service(DOMAIN, SERVICE_SHOW_MESSAGE)
    await hass.services.async_call(
        DOMAIN,
        SERVICE_SHOW_MESSAGE,
        {"message": "Hora de dormir", "timeout": 10},
        blocking=True,
    )
    assert entry.runtime_data.queue.pending == [
        {"type": "show_message", "text": "Hora de dormir", "timeout": 10}
    ]


async def test_go_to_page_enqueues(hass: HomeAssistant):
    entry = await _setup(hass)
    assert hass.services.has_service(DOMAIN, SERVICE_GO_TO_PAGE)
    await hass.services.async_call(
        DOMAIN,
        SERVICE_GO_TO_PAGE,
        {"page": 50},
        blocking=True,
    )
    assert entry.runtime_data.queue.pending == [{"type": "goto_page", "value": 50}]


async def test_go_to_percentage_enqueues_computed_page(
    hass: HomeAssistant, hass_client_no_auth
):
    entry = await _setup(hass)
    # Precisa de total_pages do snapshot para converter percentagem em página.
    client = await hass_client_no_auth()
    await client.post(f"/api/webhook/{WEBHOOK_ID}", json={"total_pages": 412})
    await hass.async_block_till_done()

    assert hass.services.has_service(DOMAIN, SERVICE_GO_TO_PERCENTAGE)
    await hass.services.async_call(
        DOMAIN,
        SERVICE_GO_TO_PERCENTAGE,
        {"percent": 50},
        blocking=True,
    )
    # round(0.5 * 412) = 206
    assert entry.runtime_data.queue.pending == [{"type": "goto_page", "value": 206}]


async def test_go_to_percentage_without_total_pages_raises(hass: HomeAssistant):
    await _setup(hass)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_GO_TO_PERCENTAGE,
            {"percent": 50},
            blocking=True,
        )


async def _two_readers(hass):
    assert await async_setup_component(hass, "webhook", {})
    entries = []
    for webhook_id in ("reader_a", "reader_b"):
        entry = MockConfigEntry(domain=DOMAIN, data={CONF_WEBHOOK_ID: webhook_id})
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        entries.append(entry)
    await hass.async_block_till_done()
    return entries


def _device_id(hass, entry):
    from homeassistant.helpers import device_registry as dr

    [device] = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return device.id


async def test_device_id_targets_one_reader(hass: HomeAssistant):
    a, b = await _two_readers(hass)
    await hass.services.async_call(
        DOMAIN,
        SERVICE_GO_TO_PAGE,
        {"page": 7, "device_id": _device_id(hass, b)},
        blocking=True,
    )
    assert a.runtime_data.queue.pending == []
    assert b.runtime_data.queue.pending == [{"type": "goto_page", "value": 7}]


async def test_no_device_id_reaches_every_reader(hass: HomeAssistant):
    a, b = await _two_readers(hass)
    await hass.services.async_call(
        DOMAIN, SERVICE_SHOW_MESSAGE, {"message": "oi"}, blocking=True
    )
    assert len(a.runtime_data.queue.pending) == 1
    assert len(b.runtime_data.queue.pending) == 1


async def test_unknown_device_id_raises(hass: HomeAssistant):
    await _two_readers(hass)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SHOW_MESSAGE,
            {"message": "oi", "device_id": "not-a-device"},
            blocking=True,
        )

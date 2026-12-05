"""The last check-in survives a reload/restart; a bad saved one is ignored."""

from datetime import timedelta

from homeassistant.const import CONF_WEBHOOK_ID
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.koreader.const import DOMAIN

WEBHOOK_ID = "koreader_test_id"


async def _setup(hass: HomeAssistant) -> MockConfigEntry:
    assert await async_setup_component(hass, "webhook", {})
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_WEBHOOK_ID: WEBHOOK_ID})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_checkin_is_saved_and_restored_on_reload(
    hass: HomeAssistant, hass_client_no_auth, hass_storage
) -> None:
    entry = await _setup(hass)
    assert hass.states.get("sensor.koreader_battery").state == "unavailable"

    client = await hass_client_no_auth()
    await client.post(
        f"/api/webhook/{WEBHOOK_ID}",
        json={"battery_level": 87, "device_model": "KindlePaperWhite3"},
    )
    await hass.async_block_till_done()
    checkin = hass.states.get("sensor.koreader_last_check_in").state

    # The delayed save lands on disk.
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
    await hass.async_block_till_done()
    key = f"{DOMAIN}.{entry.entry_id}"
    assert hass_storage[key]["data"]["payload"]["battery_level"] == 87

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.koreader_battery").state == "87"
    assert hass.states.get("sensor.koreader_last_check_in").state == checkin
    [device] = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert device.model == "KindlePaperWhite3"


async def test_reload_inside_the_save_delay_keeps_the_checkin(
    hass: HomeAssistant, hass_client_no_auth
) -> None:
    entry = await _setup(hass)
    client = await hass_client_no_auth()
    await client.post(f"/api/webhook/{WEBHOOK_ID}", json={"battery_level": 55})
    await hass.async_block_till_done()

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.koreader_battery").state == "55"


async def test_unparseable_saved_checkin_is_ignored(
    hass: HomeAssistant, hass_storage
) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_WEBHOOK_ID: WEBHOOK_ID})
    hass_storage[f"{DOMAIN}.{entry.entry_id}"] = {
        "version": 1,
        "key": f"{DOMAIN}.{entry.entry_id}",
        "data": {"payload": "not an object", "last_update": "garbage"},
    }
    assert await async_setup_component(hass, "webhook", {})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.runtime_data.snapshot is None
    assert hass.states.get("sensor.koreader_battery").state == "unavailable"


async def test_removing_the_entry_deletes_the_saved_checkin(
    hass: HomeAssistant, hass_client_no_auth, hass_storage
) -> None:
    entry = await _setup(hass)
    client = await hass_client_no_auth()
    await client.post(f"/api/webhook/{WEBHOOK_ID}", json={"battery_level": 40})
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert f"{DOMAIN}.{entry.entry_id}" in hass_storage

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert f"{DOMAIN}.{entry.entry_id}" not in hass_storage

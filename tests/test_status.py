"""The Status sensor turns off 15 minutes after the last check-in, to the second."""

from datetime import timedelta

from homeassistant.const import CONF_WEBHOOK_ID
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.koreader.const import DOMAIN

WEBHOOK_ID = "koreader_test_id"
STATUS = "binary_sensor.koreader_status"


async def _setup(hass: HomeAssistant, entry: MockConfigEntry | None = None) -> MockConfigEntry:
    assert await async_setup_component(hass, "webhook", {})
    entry = entry or MockConfigEntry(domain=DOMAIN, data={CONF_WEBHOOK_ID: WEBHOOK_ID})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _checkin(hass: HomeAssistant, client) -> None:
    resp = await client.post(f"/api/webhook/{WEBHOOK_ID}", json={"battery_level": 50})
    assert resp.status == 200
    await hass.async_block_till_done()


async def _advance(hass: HomeAssistant, freezer, **delta) -> None:
    freezer.tick(timedelta(**delta))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()


def _saved(entry: MockConfigEntry, minutes_ago: float) -> dict:
    return {
        "version": 1,
        "key": f"{DOMAIN}.{entry.entry_id}",
        "data": {
            "payload": {"battery_level": 50},
            "last_update": (dt_util.utcnow() - timedelta(minutes=minutes_ago)).isoformat(),
        },
    }


async def test_status_is_off_before_any_checkin(hass: HomeAssistant) -> None:
    await _setup(hass)
    assert hass.states.get(STATUS).state == "off"


async def test_status_turns_off_exactly_15_minutes_after_the_checkin(
    hass: HomeAssistant, hass_client_no_auth, freezer
) -> None:
    """It used to be checked every 15 minutes from start-up: up to 15 minutes late."""
    await _setup(hass)
    client = await hass_client_no_auth()
    await _advance(hass, freezer, minutes=1)
    await _checkin(hass, client)
    assert hass.states.get(STATUS).state == "on"

    await _advance(hass, freezer, minutes=14, seconds=59)
    assert hass.states.get(STATUS).state == "on"

    await _advance(hass, freezer, seconds=1)
    assert hass.states.get(STATUS).state == "off"


async def test_a_new_checkin_moves_the_moment_it_turns_off(
    hass: HomeAssistant, hass_client_no_auth, freezer
) -> None:
    await _setup(hass)
    client = await hass_client_no_auth()
    await _checkin(hass, client)
    await _advance(hass, freezer, minutes=10)
    await _checkin(hass, client)

    await _advance(hass, freezer, minutes=14, seconds=59)
    assert hass.states.get(STATUS).state == "on"

    await _advance(hass, freezer, seconds=1)
    assert hass.states.get(STATUS).state == "off"

    await _checkin(hass, client)
    assert hass.states.get(STATUS).state == "on"


async def test_status_after_a_restart_counts_from_the_saved_checkin(
    hass: HomeAssistant, hass_storage, freezer
) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_WEBHOOK_ID: WEBHOOK_ID})
    hass_storage[f"{DOMAIN}.{entry.entry_id}"] = _saved(entry, minutes_ago=10)
    await _setup(hass, entry)
    assert hass.states.get(STATUS).state == "on"

    await _advance(hass, freezer, minutes=4, seconds=59)
    assert hass.states.get(STATUS).state == "on"

    await _advance(hass, freezer, seconds=1)
    assert hass.states.get(STATUS).state == "off"


async def test_status_is_off_after_a_restart_when_the_saved_checkin_is_old(
    hass: HomeAssistant, hass_storage
) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_WEBHOOK_ID: WEBHOOK_ID})
    hass_storage[f"{DOMAIN}.{entry.entry_id}"] = _saved(entry, minutes_ago=20)
    await _setup(hass, entry)
    assert hass.states.get(STATUS).state == "off"


async def test_no_recheck_is_left_behind_when_the_reader_is_removed(
    hass: HomeAssistant, hass_client_no_auth, freezer
) -> None:
    entry = await _setup(hass)
    client = await hass_client_no_auth()
    await _checkin(hass, client)

    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    await _advance(hass, freezer, minutes=16)

    assert hass.states.get(STATUS) is None

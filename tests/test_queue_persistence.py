"""Queued commands survive a reload or restart of Home Assistant."""

from datetime import timedelta

from homeassistant.const import CONF_WEBHOOK_ID
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pykoreader import commands as kcmd
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.koreader.const import DOMAIN

WEBHOOK_ID = "koreader_test_id"
URL = f"/api/webhook/{WEBHOOK_ID}"
MESSAGE = kcmd.show_message("bedtime")


async def _setup(hass: HomeAssistant, entry: MockConfigEntry | None = None) -> MockConfigEntry:
    assert await async_setup_component(hass, "webhook", {})
    entry = entry or MockConfigEntry(domain=DOMAIN, data={CONF_WEBHOOK_ID: WEBHOOK_ID})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _reload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()


async def _checkin(hass, hass_client_no_auth) -> list[dict]:
    client = await hass_client_no_auth()
    resp = await client.post(URL, json={"battery_level": 50})
    assert resp.status == 200
    await hass.async_block_till_done()
    return (await resp.json())["commands"]


def _saved_queue(hass_storage, entry) -> list[dict]:
    return [item["command"] for item in hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]["queue"]]


async def test_a_command_queued_before_any_checkin_survives_a_reload(
    hass: HomeAssistant, hass_client_no_auth
) -> None:
    entry = await _setup(hass)
    entry.runtime_data.queue.add(MESSAGE)

    await _reload(hass, entry)

    assert entry.runtime_data.queue.pending == [MESSAGE]
    assert await _checkin(hass, hass_client_no_auth) == [MESSAGE]


async def test_a_queued_command_is_written_to_disk_without_a_reload(
    hass: HomeAssistant, hass_storage
) -> None:
    """A restart doesn't unload entries: the save has to be scheduled when queuing."""
    entry = await _setup(hass)
    await hass.services.async_call(
        "button", "press", {"entity_id": "button.koreader_refresh_screen"}, blocking=True
    )

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
    await hass.async_block_till_done()

    assert _saved_queue(hass_storage, entry) == [kcmd.refresh()]


async def test_delivered_commands_leave_the_saved_queue_at_once(
    hass: HomeAssistant, hass_client_no_auth, hass_storage
) -> None:
    """Otherwise a crash right after a check-in would deliver them twice."""
    entry = await _setup(hass)
    entry.runtime_data.queue.add(MESSAGE)
    await _reload(hass, entry)
    assert _saved_queue(hass_storage, entry) == [MESSAGE]

    assert await _checkin(hass, hass_client_no_auth) == [MESSAGE]
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=1))
    await hass.async_block_till_done()

    assert _saved_queue(hass_storage, entry) == []


async def test_a_restored_one_shot_command_keeps_its_age(
    hass: HomeAssistant, hass_client_no_auth, freezer
) -> None:
    entry = await _setup(hass)
    entry.runtime_data.queue.add(kcmd.suspend())
    entry.runtime_data.queue.add(MESSAGE)
    freezer.tick(timedelta(minutes=10))
    await _reload(hass, entry)
    assert entry.runtime_data.queue.pending == [kcmd.suspend(), MESSAGE]

    freezer.tick(timedelta(minutes=6))

    assert await _checkin(hass, hass_client_no_auth) == [MESSAGE]


async def test_bad_entries_in_a_saved_queue_are_skipped(
    hass: HomeAssistant, hass_storage
) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_WEBHOOK_ID: WEBHOOK_ID})
    now = dt_util.utcnow()
    hass_storage[f"{DOMAIN}.{entry.entry_id}"] = {
        "version": 1,
        "key": f"{DOMAIN}.{entry.entry_id}",
        "data": {
            "payload": None,
            "last_update": None,
            "queue": [
                "not an object",
                {"queued_at": "garbage", "command": MESSAGE},
                {"queued_at": "2026-12-06T00:00:00", "command": MESSAGE},  # no time zone
                {"queued_at": now.isoformat(), "command": {"value": 1}},  # no type
                {"queued_at": now.isoformat(), "command": {"type": 7}},
                {"queued_at": now.isoformat()},
                {"queued_at": now.isoformat(), "command": kcmd.set_frontlight(5)},
                # From a clock that ran ahead: must still be able to expire.
                {"queued_at": (now + timedelta(days=365)).isoformat(), "command": kcmd.suspend()},
            ],
        },
    }
    await _setup(hass, entry)

    assert entry.runtime_data.queue.pending == [kcmd.set_frontlight(5), kcmd.suspend()]


async def test_a_one_shot_command_saved_with_a_future_time_still_expires(
    hass: HomeAssistant, hass_storage, freezer
) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_WEBHOOK_ID: WEBHOOK_ID})
    hass_storage[f"{DOMAIN}.{entry.entry_id}"] = {
        "version": 1,
        "key": f"{DOMAIN}.{entry.entry_id}",
        "data": {
            "queue": [
                {
                    "queued_at": (dt_util.utcnow() + timedelta(days=365)).isoformat(),
                    "command": kcmd.suspend(),
                }
            ]
        },
    }
    await _setup(hass, entry)
    freezer.tick(timedelta(minutes=16))

    assert entry.runtime_data.queue.pending == []


async def test_a_saved_file_that_is_not_an_object_is_ignored(
    hass: HomeAssistant, hass_storage
) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_WEBHOOK_ID: WEBHOOK_ID})
    for data in (["a list"], "text", {"queue": "text"}, {"queue": {"a": 1}}):
        hass_storage[f"{DOMAIN}.{entry.entry_id}"] = {
            "version": 1,
            "key": f"{DOMAIN}.{entry.entry_id}",
            "data": data,
        }
        await _setup(hass, entry)
        assert entry.runtime_data.queue.pending == []
        assert await hass.config_entries.async_remove(entry.entry_id)
        await hass.async_block_till_done()
        entry = MockConfigEntry(domain=DOMAIN, data={CONF_WEBHOOK_ID: WEBHOOK_ID})

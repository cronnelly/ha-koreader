"""One-shot commands are dropped when the reader checks in too late for them."""

from datetime import timedelta

import pytest
from homeassistant.const import CONF_WEBHOOK_ID
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pykoreader import commands as kcmd
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.koreader.const import DOMAIN
from custom_components.koreader.queue import CHECK_PLUGIN_UPDATES

WEBHOOK_ID = "koreader_test_id"
URL = f"/api/webhook/{WEBHOOK_ID}"

ONE_SHOT = [
    kcmd.page_turn(1),
    kcmd.goto_chapter(-1),
    kcmd.goto_page(50),
    kcmd.toggle_bookmark(),
    kcmd.suspend(),
    kcmd.restart(),
]
KEPT = [
    kcmd.set_frontlight(10),
    kcmd.set_warmth(20),
    kcmd.set_frontlight_power(True),
    kcmd.set_wifi(True),
    kcmd.set_dark_mode(True),
    kcmd.show_message("bedtime"),
    kcmd.refresh(),
    kcmd.sync_now(),
    {"type": CHECK_PLUGIN_UPDATES},
]


async def _setup(hass: HomeAssistant) -> MockConfigEntry:
    assert await async_setup_component(hass, "webhook", {})
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_WEBHOOK_ID: WEBHOOK_ID})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _checkin(hass, client) -> list[dict]:
    resp = await client.post(URL, json={"battery_level": 50})
    assert resp.status == 200
    await hass.async_block_till_done()
    return (await resp.json())["commands"]


def test_every_command_type_is_classified() -> None:
    """A new command, pykoreader's or this fork's, must be put in one list on purpose."""
    builders = {name for name in dir(kcmd) if name.isupper() and isinstance(getattr(kcmd, name), str)}
    all_types = {getattr(kcmd, name) for name in builders}
    assert all_types | {CHECK_PLUGIN_UPDATES} == {c["type"] for c in ONE_SHOT + KEPT}


@pytest.mark.parametrize("command", ONE_SHOT, ids=lambda c: c["type"])
async def test_one_shot_command_is_dropped_when_the_reader_checks_in_late(
    hass: HomeAssistant, hass_client_no_auth, freezer, command
) -> None:
    """Suspend pressed at night must not fire when the reader wakes in the morning."""
    entry = await _setup(hass)
    client = await hass_client_no_auth()
    entry.runtime_data.queue.add(command)

    freezer.tick(timedelta(minutes=15, seconds=1))

    assert entry.runtime_data.queue.pending == []
    assert await _checkin(hass, client) == []


@pytest.mark.parametrize("command", ONE_SHOT, ids=lambda c: c["type"])
async def test_one_shot_command_reaches_a_reader_that_checks_in_in_time(
    hass: HomeAssistant, hass_client_no_auth, freezer, command
) -> None:
    """The plugin checks in every 5 minutes while awake: that must be soon enough."""
    entry = await _setup(hass)
    client = await hass_client_no_auth()
    entry.runtime_data.queue.add(command)

    freezer.tick(timedelta(minutes=15))

    assert await _checkin(hass, client) == [command]


async def test_settings_and_messages_wait_as_long_as_it_takes(
    hass: HomeAssistant, hass_client_no_auth, freezer
) -> None:
    entry = await _setup(hass)
    client = await hass_client_no_auth()
    for command in KEPT:
        entry.runtime_data.queue.add(command)

    freezer.tick(timedelta(days=3))

    assert await _checkin(hass, client) == KEPT


async def test_only_the_late_commands_are_dropped(
    hass: HomeAssistant, hass_client_no_auth, freezer
) -> None:
    entry = await _setup(hass)
    client = await hass_client_no_auth()
    entry.runtime_data.queue.add(kcmd.suspend())
    entry.runtime_data.queue.add(kcmd.set_frontlight(5))
    freezer.tick(timedelta(minutes=14))
    entry.runtime_data.queue.add(kcmd.page_turn(1))
    freezer.tick(timedelta(minutes=2))

    assert await _checkin(hass, client) == [kcmd.set_frontlight(5), kcmd.page_turn(1)]
    assert await _checkin(hass, client) == []


async def test_the_queue_still_keeps_only_the_latest_setting_and_twenty_commands(
    hass: HomeAssistant,
) -> None:
    entry = await _setup(hass)
    queue = entry.runtime_data.queue
    queue.add(kcmd.set_frontlight(5))
    queue.add(kcmd.page_turn(1))
    queue.add(kcmd.set_frontlight(9))
    assert queue.pending == [kcmd.page_turn(1), kcmd.set_frontlight(9)]
    assert len(queue) == 2

    for n in range(30):
        queue.add(kcmd.show_message(str(n)))
    assert len(queue) == kcmd.MAX_QUEUED_COMMANDS
    assert queue.pending[-1] == kcmd.show_message("29")

    with pytest.raises(ValueError):
        queue.add({"value": 1})


async def test_a_refreshed_one_shot_counts_from_its_latest_press(
    hass: HomeAssistant, hass_client_no_auth, freezer
) -> None:
    """Suspend replaces an older Suspend, and its age starts again."""
    entry = await _setup(hass)
    client = await hass_client_no_auth()
    entry.runtime_data.queue.add(kcmd.suspend())
    freezer.tick(timedelta(minutes=10))
    entry.runtime_data.queue.add(kcmd.suspend())
    freezer.tick(timedelta(minutes=10))

    assert await _checkin(hass, client) == [kcmd.suspend()]

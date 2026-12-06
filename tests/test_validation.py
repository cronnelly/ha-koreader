"""The webhook checks a check-in before it becomes state or is saved."""

import logging
from dataclasses import fields

import pytest
from homeassistant.const import CONF_WEBHOOK_ID
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pykoreader import Snapshot
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.koreader import (
    BOOL_FIELDS,
    MAX_PAYLOAD_BYTES,
    NUMBER_FIELDS,
    TEXT_FIELDS,
)
from custom_components.koreader.const import DOMAIN

WEBHOOK_ID = "koreader_test_id"
URL = f"/api/webhook/{WEBHOOK_ID}"

# What the plugin sends with a book open (snapshot.lua), with made-up values.
FULL_CHECKIN = {
    "last_seen": "2026-12-06T00:47:00Z",
    "device_model": "KindlePaperWhite3",
    "koreader_version": "v2026.03",
    "battery_level": 21,
    "is_charging": False,
    "frontlight": 8,
    "frontlight_on": True,
    "warmth": 0,
    "wifi_connected": True,
    "reading": True,
    "book_title": "Duna",
    "book_author": "Frank Herbert",
    "book_series": "Duna #1",
    "book_format": "EPUB",
    "book_language": "pt",
    "chapter": "Livro Um",
    "total_pages": 412,
    "current_page": 130,
    "progress_percent": 31.0,  # Lua numbers can arrive as floats
    "pages_left": 282,
    "pages_left_chapter": 12,
    "time_to_finish_book_min": 564,
    "time_to_finish_chapter_min": 24,
    "reading_speed_pph": 30,
    "reading_time_today_min": 42,
    "pages_read_today": 21,
    "session_time_min": 15,
    "total_time_min": 380,
    "annotations_count": 5,
    "highlights_count": 4,
    "notes_count": 1,
}


async def _setup(hass: HomeAssistant) -> MockConfigEntry:
    assert await async_setup_component(hass, "webhook", {})
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_WEBHOOK_ID: WEBHOOK_ID})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def test_schema_covers_every_snapshot_field() -> None:
    """A pykoreader update that adds a field must add it to the check too."""
    known = {f.name for f in fields(Snapshot)} - {"extra"}
    assert known == set(BOOL_FIELDS) | set(NUMBER_FIELDS) | set(TEXT_FIELDS)
    assert known == set(FULL_CHECKIN)


async def test_full_checkin_is_accepted(hass: HomeAssistant, hass_client_no_auth) -> None:
    entry = await _setup(hass)
    client = await hass_client_no_auth()
    resp = await client.post(URL, json={**FULL_CHECKIN, "a_new_plugin_field": [1, 2]})
    assert resp.status == 200
    assert entry.runtime_data.payload["battery_level"] == 21
    assert entry.runtime_data.snapshot.extra == {"a_new_plugin_field": [1, 2]}
    await hass.async_block_till_done()
    assert hass.states.get("sensor.koreader_book_title").state == "Duna"


@pytest.mark.parametrize(
    "bad",
    [
        {"battery_level": "abc"},
        {"progress_percent": "100"},
        {"annotations_count": True},  # a bool is an int in Python
        {"time_to_finish_book_min": 10**15},
        {"reading": "yes"},
        {"device_model": ["a", {"b": 1}]},
        {"book_title": 7},
    ],
)
async def test_wrong_types_are_refused_and_change_nothing(
    hass: HomeAssistant, hass_client_no_auth, hass_storage, caplog, bad
) -> None:
    entry = await _setup(hass)
    client = await hass_client_no_auth()
    await client.post(URL, json={"battery_level": 50})
    await hass.async_block_till_done()
    entry.runtime_data.queue.add({"type": "show_message", "text": "bedtime"})
    caplog.clear()

    resp = await client.post(URL, json={"battery_level": 60, **bad})
    await hass.async_block_till_done()

    assert resp.status == 422
    assert next(iter(bad)) in await resp.text()  # the plugin's log names the field
    assert entry.runtime_data.queue.pending == [{"type": "show_message", "text": "bedtime"}]
    assert entry.runtime_data.payload == {"battery_level": 50}
    assert hass.states.get("sensor.koreader_battery").state == "50"
    # A crash in the handler makes HA log an error naming the webhook ID, the only
    # credential: a refused check-in must not get that far.
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    await hass.config_entries.async_unload(entry.entry_id)
    assert hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]["payload"] == {"battery_level": 50}


@pytest.mark.parametrize("body", ['{"battery_level": NaN}', '{"battery_level": Infinity}'])
async def test_non_finite_numbers_are_refused(hass: HomeAssistant, hass_client_no_auth, body) -> None:
    await _setup(hass)
    client = await hass_client_no_auth()
    resp = await client.post(URL, data=body, headers={"Content-Type": "application/json"})
    assert resp.status == 422


async def test_null_means_absent(hass: HomeAssistant, hass_client_no_auth) -> None:
    entry = await _setup(hass)
    client = await hass_client_no_auth()
    resp = await client.post(URL, json={"battery_level": None, "book_title": None, "reading": None})
    assert resp.status == 200
    assert entry.runtime_data.snapshot.battery_level is None


async def test_oversized_body_is_refused(hass: HomeAssistant, hass_client_no_auth) -> None:
    entry = await _setup(hass)
    client = await hass_client_no_auth()
    resp = await client.post(URL, json={"junk": "x" * MAX_PAYLOAD_BYTES})
    assert resp.status == 413
    assert entry.runtime_data.payload is None


async def test_deeply_nested_json_is_refused(hass: HomeAssistant, hass_client_no_auth, caplog) -> None:
    await _setup(hass)
    client = await hass_client_no_auth()
    resp = await client.post(
        URL, data="[" * 30000 + "]" * 30000, headers={"Content-Type": "application/json"}
    )
    assert resp.status in (400, 422)
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


async def test_long_text_is_cut_to_what_a_state_can_hold(
    hass: HomeAssistant, hass_client_no_auth
) -> None:
    await _setup(hass)
    client = await hass_client_no_auth()
    assert (await client.post(URL, json={"book_title": "t" * 300})).status == 200
    await hass.async_block_till_done()
    assert hass.states.get("sensor.koreader_book_title").state == "t" * 255


async def test_bad_saved_checkin_from_an_older_version_is_ignored(
    hass: HomeAssistant, hass_client_no_auth, hass_storage
) -> None:
    """0.7.0/0.7.1 could save wrong types; they must not stop sensors loading."""
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_WEBHOOK_ID: WEBHOOK_ID})
    hass_storage[f"{DOMAIN}.{entry.entry_id}"] = {
        "version": 1,
        "key": f"{DOMAIN}.{entry.entry_id}",
        "data": {"payload": {"battery_level": "abc"}, "last_update": "2026-12-06T00:00:00+00:00"},
    }
    assert await async_setup_component(hass, "webhook", {})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.snapshot is None
    assert entry.runtime_data.last_update is None

    client = await hass_client_no_auth()
    await client.post(URL, json={"battery_level": 77})
    await hass.async_block_till_done()
    assert hass.states.get("sensor.koreader_battery").state == "77"

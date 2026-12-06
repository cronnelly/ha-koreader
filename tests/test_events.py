"""Testa os eventos disparados em transições de telemetria."""

from homeassistant.const import CONF_WEBHOOK_ID
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
)

from custom_components.koreader.const import (
    ATTR_EVENT_TYPE,
    DOMAIN,
    EVENT_BOOK_CHANGED,
    EVENT_BOOK_FINISHED,
    EVENT_HIGHLIGHT_ADDED,
    EVENT_KOREADER,
    EVENT_SESSION_ENDED,
    EVENT_SESSION_STARTED,
)

WEBHOOK_ID = "koreader_test_id"


async def _setup(hass):
    assert await async_setup_component(hass, "webhook", {})
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_WEBHOOK_ID: WEBHOOK_ID})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _post(client, **payload):
    resp = await client.post(f"/api/webhook/{WEBHOOK_ID}", json=payload)
    assert resp.status == 200


def _types(events):
    return [e.data[ATTR_EVENT_TYPE] for e in events]


async def test_session_started_and_ended(hass: HomeAssistant, hass_client_no_auth):
    await _setup(hass)
    client = await hass_client_no_auth()
    events = async_capture_events(hass, EVENT_KOREADER)

    await _post(client, reading=False)
    await _post(client, reading=True)
    await _post(client, reading=False)
    await hass.async_block_till_done()

    types = _types(events)
    assert EVENT_SESSION_STARTED in types
    assert EVENT_SESSION_ENDED in types


async def test_highlight_added_on_count_increase(
    hass: HomeAssistant, hass_client_no_auth
):
    await _setup(hass)
    client = await hass_client_no_auth()
    events = async_capture_events(hass, EVENT_KOREADER)

    await _post(client, annotations_count=2)
    await _post(client, annotations_count=5)
    await hass.async_block_till_done()

    assert EVENT_HIGHLIGHT_ADDED in _types(events)


async def test_book_finished_on_progress_100(hass: HomeAssistant, hass_client_no_auth):
    await _setup(hass)
    client = await hass_client_no_auth()
    events = async_capture_events(hass, EVENT_KOREADER)

    await _post(client, progress_percent=80)
    await _post(client, progress_percent=100)
    await hass.async_block_till_done()

    assert EVENT_BOOK_FINISHED in _types(events)


async def test_book_changed_on_title_change(hass: HomeAssistant, hass_client_no_auth):
    await _setup(hass)
    client = await hass_client_no_auth()
    events = async_capture_events(hass, EVENT_KOREADER)

    await _post(client, book_title="Duna")
    await _post(client, book_title="Fundação")
    await hass.async_block_till_done()

    assert EVENT_BOOK_CHANGED in _types(events)


async def test_no_spurious_events_on_first_snapshot(
    hass: HomeAssistant, hass_client_no_auth
):
    await _setup(hass)
    client = await hass_client_no_auth()
    events = async_capture_events(hass, EVENT_KOREADER)

    # Primeiro snapshot já lendo não deve disparar session_ended nem book_changed.
    await _post(client, reading=True, book_title="Duna", progress_percent=10)
    await hass.async_block_till_done()

    assert EVENT_SESSION_ENDED not in _types(events)
    assert EVENT_BOOK_CHANGED not in _types(events)
    assert EVENT_BOOK_FINISHED not in _types(events)


# "Finished" and "highlight added" compare a check-in with the one before it, which
# only means something when both are about the same book.

FINISHED_WITH_HIGHLIGHTS = {"book_title": "A", "annotations_count": 5, "progress_percent": 100}


async def test_first_checkin_of_a_finished_book_fires_no_progress_events(
    hass: HomeAssistant, hass_client_no_auth
):
    await _setup(hass)
    client = await hass_client_no_auth()
    events = async_capture_events(hass, EVENT_KOREADER)

    await _post(client, reading=True, **FINISHED_WITH_HIGHLIGHTS)
    await hass.async_block_till_done()

    assert _types(events) == [EVENT_SESSION_STARTED]


async def test_reopening_a_book_after_a_checkin_without_one_fires_nothing(
    hass: HomeAssistant, hass_client_no_auth
):
    await _setup(hass)
    client = await hass_client_no_auth()
    await _post(client, reading=True, **FINISHED_WITH_HIGHLIGHTS)
    # Awake in the file browser: the plugin sends no book fields at all.
    await _post(client, reading=True)
    await hass.async_block_till_done()
    events = async_capture_events(hass, EVENT_KOREADER)

    await _post(client, reading=True, **FINISHED_WITH_HIGHLIGHTS)
    await hass.async_block_till_done()

    assert _types(events) == []


async def test_switching_to_a_book_with_more_highlights_is_only_a_book_change(
    hass: HomeAssistant, hass_client_no_auth
):
    await _setup(hass)
    client = await hass_client_no_auth()
    await _post(client, reading=True, book_title="B", annotations_count=2, progress_percent=10)
    await hass.async_block_till_done()
    events = async_capture_events(hass, EVENT_KOREADER)

    await _post(client, reading=True, **FINISHED_WITH_HIGHLIGHTS)
    await hass.async_block_till_done()

    assert _types(events) == [EVENT_BOOK_CHANGED]


async def test_same_book_still_fires_finished_and_highlight_added(
    hass: HomeAssistant, hass_client_no_auth
):
    await _setup(hass)
    client = await hass_client_no_auth()
    await _post(client, reading=True, book_title="A", annotations_count=0, progress_percent=99)
    await hass.async_block_till_done()
    events = async_capture_events(hass, EVENT_KOREADER)

    await _post(client, reading=True, book_title="A", annotations_count=1, progress_percent=100)
    await hass.async_block_till_done()

    assert sorted(_types(events)) == sorted([EVENT_BOOK_FINISHED, EVENT_HIGHLIGHT_ADDED])

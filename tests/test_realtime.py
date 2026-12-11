"""The connection a reader may hold open, over which Home Assistant rings."""

import asyncio

import pytest
from homeassistant.components import webhook
from homeassistant.const import CONF_WEBHOOK_ID, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant, State
from homeassistant.setup import async_setup_component
from homeassistant.util.aiohttp import MockRequest
from pykoreader import commands as kcmd
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    mock_restore_cache,
)

from custom_components.koreader import realtime
from custom_components.koreader.const import DOMAIN

WEBHOOK_ID = "koreader_test_id"
URL = f"/api/webhook/{WEBHOOK_ID}"
SSE = {"Accept": "text/event-stream"}
SWITCH = "switch.koreader_realtime_link"
SENSOR = "sensor.koreader_realtime_transport"
OK = b": ok\n\n"
RING = b"event: ring\ndata: 1\n\n"


@pytest.fixture(autouse=True)
def _short_times(monkeypatch):
    """Seconds become fractions, so a heartbeat or a wait can be watched."""
    monkeypatch.setattr(realtime, "MIN_HEARTBEAT", 1)
    monkeypatch.setattr(realtime, "MIN_WAIT", 1)
    monkeypatch.setattr(realtime, "TICK", 0.05)
    monkeypatch.setattr(realtime, "LONG_POLL_GRACE", 0.2)


@pytest.fixture
async def reader(hass: HomeAssistant, hass_client_no_auth):
    """A reader with the switch on; unloaded afterwards, so nothing is left held."""
    assert await async_setup_component(hass, "webhook", {})
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_WEBHOOK_ID: WEBHOOK_ID})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await _switch(hass, True)
    client = await hass_client_no_auth()
    link = entry.runtime_data.link
    yield entry, client
    link.stop()
    await asyncio.sleep(0.1)


async def _switch(hass: HomeAssistant, on: bool) -> None:
    await hass.services.async_call(
        "switch", "turn_on" if on else "turn_off", {"entity_id": SWITCH}, blocking=True
    )


async def _press(hass: HomeAssistant, button: str = "next_page") -> None:
    await hass.services.async_call(
        "button", "press", {"entity_id": f"button.koreader_{button}"}, blocking=True
    )


async def _event(resp) -> bytes:
    return await asyncio.wait_for(resp.content.readuntil(b"\n\n"), 3)


async def _silent(resp, seconds: float = 0.3) -> bool:
    """Nothing arrives on the stream for a while."""
    try:
        await asyncio.wait_for(resp.content.readuntil(b"\n\n"), seconds)
    except TimeoutError:
        return True
    return False


async def _checkin(client, payload=None) -> dict:
    resp = await client.post(URL, json={"battery_level": 50} if payload is None else payload)
    assert resp.status == 200
    return await resp.json()


async def _until(condition, seconds: float = 2) -> bool:
    for _ in range(int(seconds / 0.02)):
        if condition():
            return True
        await asyncio.sleep(0.02)
    return False


def test_seconds_from_a_query_value() -> None:
    """Whole numbers within bounds; anything else is the default."""
    seconds = realtime._seconds
    assert seconds("120", 50, 15) == 120
    assert seconds("3", 50, 15) == 15
    assert seconds("99999", 50, 15) == realtime.MAX_SECONDS
    for bad in (None, "", "abc", "-5", "1e3", "12.5", " 20", "٣٠", "1234567"):
        assert seconds(bad, 50, 15) == 50


async def test_offered_only_while_the_switch_is_on(hass: HomeAssistant, reader) -> None:
    entry, client = reader
    assert (await _checkin(client))["realtime"] == {"heartbeat": 50, "wait": 50}

    await _switch(hass, False)
    assert await _checkin(client) == {"commands": []}
    assert (await client.get(URL, headers=SSE)).status == 403
    assert (await client.post(f"{URL}?wait=1")).status == 403

    await _switch(hass, True)
    assert "realtime" in await _checkin(client)
    # A GET that doesn't ask for a stream is nothing we serve.
    assert (await client.get(URL)).status == 405


async def test_the_switch_is_off_by_default_and_remembers_on(
    hass: HomeAssistant, hass_client_no_auth
) -> None:
    mock_restore_cache(hass, [State(SWITCH, "on")])
    assert await async_setup_component(hass, "webhook", {})
    restored = MockConfigEntry(domain=DOMAIN, data={CONF_WEBHOOK_ID: WEBHOOK_ID})
    restored.add_to_hass(hass)
    fresh = MockConfigEntry(
        domain=DOMAIN, data={CONF_WEBHOOK_ID: "another_id", "name": "KOReader Two"}
    )
    fresh.add_to_hass(hass)
    assert await hass.config_entries.async_setup(restored.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(SWITCH).state == "on"
    assert hass.states.get("switch.koreader_two_realtime_link").state == "off"
    client = await hass_client_no_auth()
    assert "realtime" in await _checkin(client)
    resp = await client.post("/api/webhook/another_id", json={"battery_level": 50})
    assert await resp.json() == {"commands": []}


async def test_the_webhook_answers_only_once_the_switch_is_remembered(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """During a start a reader must not be told "switched off" by mistake."""
    mock_restore_cache(hass, [State(SWITCH, "on")])
    assert await async_setup_component(hass, "webhook", {})
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_WEBHOOK_ID: WEBHOOK_ID})
    entry.add_to_hass(hass)
    enabled_at_register = []
    register = webhook.async_register

    def spy(*args, **kwargs):
        enabled_at_register.append(entry.runtime_data.link.enabled)
        return register(*args, **kwargs)

    monkeypatch.setattr(webhook, "async_register", spy)
    assert await hass.config_entries.async_setup(entry.entry_id)

    assert enabled_at_register == [True]


async def test_stream_rings_once_for_the_commands_that_wait(
    hass: HomeAssistant, reader
) -> None:
    entry, client = reader
    assert hass.states.get(SENSOR).state == "off"
    resp = await client.get(URL, headers=SSE)
    assert resp.status == 200
    assert resp.headers["Content-Type"].startswith("text/event-stream")
    assert resp.headers["Cache-Control"] == "no-store"
    assert "Content-Encoding" not in resp.headers
    assert await _event(resp) == OK
    assert hass.states.get(SENSOR).state == "sse"

    await _press(hass)
    assert await _event(resp) == RING
    # A second command before the check-in: the check-in that is coming takes both.
    await _press(hass, "previous_page")
    assert await _silent(resp)
    assert len((await _checkin(client))["commands"]) == 2

    # A command after the check-in took the others rings again.
    await _press(hass)
    assert await _event(resp) == RING
    assert entry.runtime_data.link.counts == {"streams": 1, "polls": 0, "rings": 2}
    resp.close()


async def test_a_refused_check_in_does_not_ring_again(hass: HomeAssistant, reader) -> None:
    entry, client = reader
    resp = await client.get(URL, headers=SSE)
    assert await _event(resp) == OK
    await _press(hass)
    assert await _event(resp) == RING

    refused = await client.post(URL, json={"battery_level": "full"})
    assert refused.status == 422
    assert len(entry.runtime_data.queue) == 1
    await _press(hass, "previous_page")
    # Nothing more on the stream: the commands wait for a check-in that works.
    assert await _silent(resp)
    assert len((await _checkin(client))["commands"]) == 2
    resp.close()


async def test_a_new_stream_rings_for_commands_already_waiting(
    hass: HomeAssistant, reader
) -> None:
    """Commands kept across a restart, or queued while nothing was held."""
    entry, client = reader
    entry.runtime_data.queue.restore(
        [{"queued_at": "2026-01-01T00:00:00+00:00", "command": kcmd.refresh()}]
    )
    resp = await client.get(URL, headers=SSE)
    assert await _event(resp) == OK
    assert await _event(resp) == RING
    resp.close()
    assert await _until(lambda: entry.runtime_data.link.transport == "off")

    # Still waiting, and the ring may have been lost with the old stream.
    again = await client.get(URL, headers=SSE)
    assert await _event(again) == OK
    assert await _event(again) == RING
    again.close()


async def test_heartbeat_on_an_idle_stream(reader) -> None:
    _entry, client = reader
    resp = await client.get(f"{URL}?hb=1", headers=SSE)
    assert await _event(resp) == OK
    assert await _event(resp) == b": hb\n\n"
    assert await _event(resp) == b": hb\n\n"
    resp.close()


async def test_a_newer_stream_replaces_the_older(hass: HomeAssistant, reader) -> None:
    entry, client = reader
    first = await client.get(URL, headers=SSE)
    assert await _event(first) == OK
    second = await client.get(URL, headers=SSE)
    assert await _event(second) == OK

    assert await _event(first) == b"event: bye\ndata: replaced\n\n"
    assert await first.content.read() == b""
    # The older one ending changes nothing for the newer.
    assert hass.states.get(SENSOR).state == "sse"
    await _press(hass)
    assert await _event(second) == RING
    second.close()


async def test_switching_off_ends_the_stream(hass: HomeAssistant, reader) -> None:
    _entry, client = reader
    resp = await client.get(URL, headers=SSE)
    assert await _event(resp) == OK
    await _switch(hass, False)
    assert await _event(resp) == b"event: bye\ndata: off\n\n"
    assert await resp.content.read() == b""
    assert hass.states.get(SENSOR).state == "off"


@pytest.mark.parametrize("how", ["unload", "stop"])
async def test_unload_and_stop_end_what_is_held(hass: HomeAssistant, reader, how) -> None:
    entry, client = reader
    resp = await client.get(URL, headers=SSE)
    assert await _event(resp) == OK

    async def _end() -> None:
        if how == "unload":
            assert await hass.config_entries.async_unload(entry.entry_id)
        else:
            hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
            await hass.async_block_till_done()

    link = entry.runtime_data.link
    await _end()
    assert await _event(resp) == b"event: bye\ndata: stop\n\n"
    assert await resp.content.read() == b""
    assert link.transport == "off"
    if how == "stop":
        # Nothing new is held while Home Assistant goes down, and none is offered.
        assert (await client.get(URL, headers=SSE)).status == 503
        assert (await client.post(f"{URL}?wait=30")).status == 503
        assert await _checkin(client) == {"commands": []}


async def test_stop_ends_a_held_poll(hass: HomeAssistant, reader) -> None:
    entry, client = reader
    poll = asyncio.create_task(client.post(f"{URL}?wait=30"))
    assert await _until(lambda: entry.runtime_data.link.transport == "long_poll")
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    resp = await asyncio.wait_for(poll, 3)
    assert await resp.json() == {"ring": False, "bye": "stop"}
    assert entry.runtime_data.link.transport == "off"


async def test_a_reader_that_goes_away_is_noticed(hass: HomeAssistant, reader) -> None:
    entry, client = reader
    link = entry.runtime_data.link
    resp = await client.get(URL, headers=SSE)
    assert await _event(resp) == OK
    resp.close()
    assert await _until(lambda: link.transport == "off")
    assert link._current is None

    # A command now rings nobody, and the next stream starts clean.
    await _press(hass)
    back = await client.get(URL, headers=SSE)
    assert await _event(back) == OK
    assert await _event(back) == RING
    back.close()


async def test_a_reader_that_says_it_holds_nothing_ends_a_stale_stream(
    hass: HomeAssistant, reader, monkeypatch
) -> None:
    """Through a proxy nobody tells Home Assistant that the reader left."""
    entry, client = reader
    link = entry.runtime_data.link
    resp = await client.get(URL, headers=SSE)
    assert await _event(resp) == OK

    # Too fresh: the reader may have written "off" before this stream opened.
    await _checkin(client, {"battery_level": 50, "realtime": "off"})
    assert link.transport == "sse"
    # A plugin that doesn't say, and one that agrees, change nothing.
    await _checkin(client)
    await _checkin(client, {"battery_level": 50, "realtime": "sse"})
    assert link.transport == "sse" and link.reader_says == "sse"
    assert await _silent(resp)

    monkeypatch.setattr(realtime, "REPORT_GRACE", 0)
    await _checkin(client, {"battery_level": 50, "realtime": "off"})
    assert hass.states.get(SENSOR).state == "off"
    assert await _event(resp) == b"event: bye\ndata: gone\n\n"
    assert await _until(lambda: link._current is None)
    # Said for the moment only: not part of the check-in that is kept and saved.
    assert "realtime" not in entry.runtime_data.payload


async def test_a_reader_that_says_off_does_not_end_its_own_long_poll(
    reader, monkeypatch
) -> None:
    """Its first poll is held before the reader can know that polls work."""
    entry, client = reader
    link = entry.runtime_data.link
    monkeypatch.setattr(realtime, "REPORT_GRACE", 0)
    poll = asyncio.create_task(client.post(URL, params={"wait": "1"}))
    assert await _until(lambda: link.transport == "long_poll")
    await _checkin(client, {"battery_level": 50, "realtime": "off"})
    assert link.transport == "long_poll"
    assert await (await poll).json() == {"ring": False}


async def test_a_reader_must_name_a_transport_that_exists(reader) -> None:
    _entry, client = reader
    resp = await client.post(URL, json={"battery_level": 50, "realtime": "carrier pigeon"})
    assert resp.status == 422
    assert "realtime" in await resp.text()


async def test_long_poll_answers_on_a_ring_or_after_the_wait(
    hass: HomeAssistant, reader
) -> None:
    entry, client = reader
    link = entry.runtime_data.link

    resp = await client.post(f"{URL}?wait=1")
    assert resp.status == 200
    assert resp.headers["Cache-Control"] == "no-store"
    assert await resp.json() == {"ring": False}
    # Between two polls the reader still counts as on long poll, for a moment.
    assert hass.states.get(SENSOR).state == "long_poll"
    assert await _until(lambda: link.transport == "off")

    poll = asyncio.create_task(client.post(f"{URL}?wait=30"))
    assert await _until(lambda: link._current is not None)
    await _press(hass)
    assert await (await asyncio.wait_for(poll, 3)).json() == {"ring": True}

    # Rung already and the commands still wait: the next poll is held, not answered
    # at once, so a check-in that keeps failing can't make it spin.
    assert await (await client.post(f"{URL}?wait=1")).json() == {"ring": False}

    # Queued between two polls: the next poll answers at once.
    assert len((await _checkin(client))["commands"]) == 1
    await _press(hass)
    assert await (await asyncio.wait_for(client.post(f"{URL}?wait=30"), 3)).json() == {
        "ring": True
    }
    assert link.counts == {"streams": 0, "polls": 4, "rings": 2}
    assert await _until(lambda: link.transport == "off")


async def test_a_newer_poll_replaces_the_older(reader) -> None:
    entry, client = reader
    link = entry.runtime_data.link
    first = asyncio.create_task(client.post(f"{URL}?wait=30"))
    assert await _until(lambda: link._current is not None)
    held = link._current
    second = asyncio.create_task(client.post(f"{URL}?wait=1"))
    assert await (await asyncio.wait_for(first, 3)).json() == {
        "ring": False,
        "bye": "replaced",
    }
    assert link._current is not held
    assert link.transport == "long_poll"
    assert await (await asyncio.wait_for(second, 3)).json() == {"ring": False}
    assert await _until(lambda: link.transport == "off")


async def test_a_ring_into_a_poll_nobody_waits_on_is_rung_again(
    hass: HomeAssistant, reader
) -> None:
    entry, client = reader
    link = entry.runtime_data.link
    poll = asyncio.create_task(client.post(f"{URL}?wait=30"))
    assert await _until(lambda: link._current is not None)
    held = link._current
    poll.cancel()  # the reader's connection drops
    await asyncio.sleep(0.2)
    await _press(hass)
    assert await _until(lambda: link._current is not held)
    assert await (await asyncio.wait_for(client.post(f"{URL}?wait=30"), 3)).json() == {
        "ring": True
    }


async def test_only_a_real_http_request_is_held(hass: HomeAssistant, reader) -> None:
    """A cloudhook or a webhook sent over the websocket can't be kept open."""
    for method, query in (("GET", ""), ("POST", "wait=1")):
        resp = await webhook.async_handle_webhook(
            hass,
            WEBHOOK_ID,
            MockRequest(
                content=b"", mock_source="test", method=method, headers=SSE,
                query_string=query,
            ),
        )
        assert resp.status == 405


async def test_diagnostics_show_the_link(hass: HomeAssistant, reader) -> None:
    from custom_components.koreader.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    entry, _client = reader
    data = await async_get_config_entry_diagnostics(hass, entry)
    assert data["realtime"] == {
        "enabled": True, "transport": "off", "reader_says": None,
        "streams": 0, "polls": 0, "rings": 0,
    }

"""A connection each reader may hold open, over which Home Assistant rings.

A ring says "a command is waiting" and nothing else: the reader then checks in the
usual way and gets its commands in the reply. So nothing is lost or repeated when
the connection breaks, and a reader without it works as before, on timed check-ins.

Two ways to hold the connection, tried by the reader in this order:

* a stream (server-sent events): ``GET`` on the webhook with
  ``Accept: text/event-stream``, optionally ``?hb=<seconds>``;
* a long poll: ``POST`` on the webhook with ``?wait=<seconds>`` and no body.

Both are refused with 403 unless the reader's *Realtime link* switch is on.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from http import HTTPStatus

from aiohttp import web
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later

from .const import signal_realtime

TRANSPORT_OFF = "off"
TRANSPORT_SSE = "sse"
TRANSPORT_LONG_POLL = "long_poll"
TRANSPORTS = [TRANSPORT_OFF, TRANSPORT_LONG_POLL, TRANSPORT_SSE]

# Seconds between two lines on an idle stream, and how long a poll is held. The
# defaults stay under the 60 s many proxies allow; the upper bound under 10 minutes.
HEARTBEAT = 50
MIN_HEARTBEAT = 15
WAIT = 50
MIN_WAIT = 5
MAX_SECONDS = 540
# How often an idle stream looks whether its reader is still there.
TICK = 5
# Between two polls the reader is still on long poll.
LONG_POLL_GRACE = 15

# Why Home Assistant ended a connection on purpose. Anything else is a failure.
BYE_OFF = "off"  # the switch was turned off: wait to be offered again
BYE_STOP = "stop"  # Home Assistant is stopping or reloading: come back later
BYE_REPLACED = "replaced"  # the same reader opened a newer connection
BYE_GONE = "gone"  # the reader says it holds nothing: come back if that was wrong
# A reader's "I hold nothing" is older than its check-in: a connection younger than
# this (seconds) may have been opened after the reader wrote it.
REPORT_GRACE = 10

_RING = "ring"
_NO_STORE = {"Cache-Control": "no-store"}


def _seconds(raw: str | None, default: int, lowest: int) -> int:
    """A whole number of seconds from a query value, or the default."""
    if raw is None or not raw.isascii() or not raw.isdigit() or len(raw) > 6:
        return default
    return min(max(int(raw), lowest), MAX_SECONDS)


class RealtimeLink:
    """One reader's held connection: at most one at a time."""

    def __init__(
        self, hass: HomeAssistant, entry_id: str, pending: Callable[[], bool]
    ) -> None:
        self._hass = hass
        self._entry_id = entry_id
        # Whether commands are waiting for the reader right now.
        self._pending = pending
        self.enabled = False
        # Home Assistant is stopping, or the reader was unloaded: hold nothing more.
        self._stopped = False
        self.transport = TRANSPORT_OFF
        # A ring went out for the commands that are waiting now. Cleared by the
        # check-in that takes them.
        self._rung = False
        # The connection being served; it gets a ring or the reason to end.
        self._current: asyncio.Queue[str] | None = None
        self._grace: CALLBACK_TYPE | None = None
        self._taken_at = 0.0
        # What the reader last said it holds; None from a plugin that doesn't say.
        self.reader_says: str | None = None
        self.counts = {"streams": 0, "polls": 0, "rings": 0}

    @property
    def offer(self) -> dict[str, int] | None:
        """What a check-in's reply tells the reader, or None while switched off."""
        if not self.enabled or self._stopped:
            return None
        return {"heartbeat": HEARTBEAT, "wait": WAIT}

    def _refusal(self) -> web.Response | None:
        """Why no connection is held now, if so."""
        if self._stopped:
            status = HTTPStatus.SERVICE_UNAVAILABLE  # come back later
        elif not self.enabled:
            status = HTTPStatus.FORBIDDEN  # wait to be offered it again
        else:
            return None
        return web.Response(status=status, headers=_NO_STORE)

    @callback
    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        if not enabled:
            self.close(BYE_OFF)

    @callback
    def ring(self) -> None:
        """A command was queued."""
        if self._current is not None and not self._rung:
            self._rung = True
            self._current.put_nowait(_RING)

    @callback
    def checked_in(self) -> None:
        """A check-in took the waiting commands: the next one rings again."""
        self._rung = False

    @callback
    def stop(self) -> None:
        """End the held connection and take no new one."""
        self._stopped = True
        self.close(BYE_STOP)

    @callback
    def close(self, reason: str) -> None:
        """End the held connection, if any, telling the reader why."""
        if self._current is not None:
            self._current.put_nowait(reason)
        self._cancel_grace()
        self._set_transport(TRANSPORT_OFF)

    def reported(self, transport: str | None) -> None:
        """Take what a check-in says the reader holds.

        Through a proxy, Home Assistant is not told when a reader leaves: the
        connection looks held until a write fails, minutes later. A reader that
        says "off" ends that here. Streams only: a long poll ends by itself, and
        the reader only says "long_poll" once its first poll was answered.
        """
        self.reader_says = transport
        if transport != TRANSPORT_OFF or self._current is None:
            return
        if self.transport != TRANSPORT_SSE:
            return
        if time.monotonic() - self._taken_at >= REPORT_GRACE:
            self.close(BYE_GONE)

    def _cancel_grace(self) -> None:
        if self._grace is not None:
            self._grace()
            self._grace = None

    def _set_transport(self, transport: str) -> None:
        if transport != self.transport:
            self.transport = transport
            async_dispatcher_send(self._hass, signal_realtime(self._entry_id))

    def _take(self, transport: str) -> asyncio.Queue[str]:
        """Make a new connection the current one; an older one is told to go."""
        if self._current is not None:
            self._current.put_nowait(BYE_REPLACED)
        self._cancel_grace()
        self._current = asyncio.Queue()
        self._taken_at = time.monotonic()
        self._set_transport(transport)
        return self._current

    def _release(self, mine: asyncio.Queue[str], grace: float = 0) -> None:
        """A connection ended. Only the current one may change what is shown."""
        if self._current is not mine:
            return
        self._current = None
        if grace and self.enabled and self.transport == TRANSPORT_LONG_POLL:

            @callback
            def _expired(_now: object) -> None:
                self._grace = None
                self._set_transport(TRANSPORT_OFF)

            self._grace = async_call_later(self._hass, grace, _expired)
        else:
            self._set_transport(TRANSPORT_OFF)

    async def stream(self, request: web.Request) -> web.StreamResponse:
        """Hold a stream open: a first line at once, rings, heartbeats."""
        if (refusal := self._refusal()) is not None:
            return refusal
        heartbeat = _seconds(request.query.get("hb"), HEARTBEAT, MIN_HEARTBEAT)
        response = web.StreamResponse(
            headers={**_NO_STORE, "X-Accel-Buffering": "no"}
        )
        response.content_type = "text/event-stream"

        # Taken before the first await, so a switch-off or a stop meanwhile ends it.
        mine = self._take(TRANSPORT_SSE)
        self.counts["streams"] += 1
        loop = asyncio.get_running_loop()
        try:
            await response.prepare(request)
            await response.write(b": ok\n\n")
            # A new stream: whatever rang before may never have arrived.
            self._rung = False
            if self._pending():
                self.ring()
            beat_at = loop.time() + heartbeat
            while True:
                try:
                    async with asyncio.timeout(
                        max(0.0, min(TICK, beat_at - loop.time()))
                    ):
                        message = await mine.get()
                except TimeoutError:
                    if request.transport is None:
                        break  # the reader went away
                    if loop.time() >= beat_at:
                        await response.write(b": hb\n\n")
                        beat_at = loop.time() + heartbeat
                    continue
                if message != _RING:
                    await response.write(f"event: bye\ndata: {message}\n\n".encode())
                    break
                self.counts["rings"] += 1
                await response.write(b"event: ring\ndata: 1\n\n")
                beat_at = loop.time() + heartbeat
            await response.write_eof()
        except ConnectionError:
            pass  # the reader went away while we were writing
        finally:
            self._release(mine)
        return response

    async def long_poll(self, request: web.Request) -> web.Response:
        """Answer when a command is queued, or after the wait."""
        if (refusal := self._refusal()) is not None:
            return refusal
        wait = _seconds(request.query.get("wait"), WAIT, MIN_WAIT)
        mine = self._take(TRANSPORT_LONG_POLL)
        self.counts["polls"] += 1
        reply: dict[str, object] = {"ring": False}
        try:
            # Not rung yet for what is waiting: a command queued between two polls.
            if self._pending() and not self._rung:
                self.ring()
            try:
                async with asyncio.timeout(wait):
                    message = await mine.get()
            except TimeoutError:
                pass
            else:
                if message == _RING:
                    self.counts["rings"] += 1
                    reply["ring"] = True
                    if request.transport is None:
                        # The reader went away: its next poll must ring again.
                        self._rung = False
                else:
                    reply["bye"] = message
        finally:
            self._release(mine, LONG_POLL_GRACE)
        return web.json_response(reply, headers=_NO_STORE)

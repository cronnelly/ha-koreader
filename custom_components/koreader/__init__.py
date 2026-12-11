"""Integração KOReader: recebe telemetria por webhook e devolve comandos."""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from http import HTTPStatus

import voluptuous as vol
from aiohttp import hdrs, web
from homeassistant.components import webhook
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_WEBHOOK_ID, EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import (
    config_entry_flow,
)
from homeassistant.helpers import (
    config_validation as cv,
)
from homeassistant.helpers import (
    device_registry as dr,
)
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from pykoreader import Snapshot, parse_payload
from pykoreader import commands as kcmd

from .const import (
    ATTR_DEVICE_ID,
    ATTR_EVENT_TYPE,
    ATTR_MESSAGE,
    ATTR_PAGE,
    ATTR_PERCENT,
    ATTR_TIMEOUT,
    DOMAIN,
    EVENT_BOOK_CHANGED,
    EVENT_BOOK_FINISHED,
    EVENT_HIGHLIGHT_ADDED,
    EVENT_KOREADER,
    EVENT_SESSION_ENDED,
    EVENT_SESSION_STARTED,
    SERVICE_GO_TO_PAGE,
    SERVICE_GO_TO_PERCENTAGE,
    SERVICE_SHOW_MESSAGE,
    signal_update,
)
from .queue import CommandQueue
from .realtime import TRANSPORTS, RealtimeLink

_LOGGER = logging.getLogger(__name__)

# The last check-in is saved to .storage/koreader.<entry_id> so the sensors keep
# their values across a Home Assistant restart (the device may be asleep for hours).
STORAGE_VERSION = 1
SAVE_DELAY = 10

# A real check-in is about 1 KiB; HA itself would accept 16 MiB.
MAX_PAYLOAD_BYTES = 64 * 1024
# HA's limit for a state, and far more than a title or model needs.
MAX_TEXT_LENGTH = 255
# Keeps minutes and page counts inside what datetime arithmetic can take.
MAX_NUMBER = 10**9
# Plugins with an update waiting that a check-in may list; the plugin sends 20 at most.
MAX_LISTED_PLUGINS = 50


def _number(value: object) -> int | float:
    """A finite JSON number; the plugin's Lua numbers may arrive as floats."""
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or abs(value) > MAX_NUMBER
    ):
        raise vol.Invalid("expected a number")
    return value


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise vol.Invalid("expected text")
    return value[:MAX_TEXT_LENGTH]


# One plugin with an update waiting. Keys this doesn't know are dropped.
PLUGIN_SCHEMA = vol.Schema(
    {
        vol.Required("name"): _text,
        vol.Optional("installed"): vol.Any(None, _text),
        vol.Optional("available"): vol.Any(None, _text),
    },
    extra=vol.REMOVE_EXTRA,
)


def _plugin_list(value: object) -> list[dict]:
    # Lua has one table type: an empty list arrives as {}.
    if value == {}:
        return []
    if not isinstance(value, list) or len(value) > MAX_LISTED_PLUGINS:
        raise vol.Invalid("expected a short list of plugins")
    return [PLUGIN_SCHEMA(item) for item in value]


BOOL_FIELDS = ("reading", "is_charging", "wifi_connected", "frontlight_on")
NUMBER_FIELDS = (
    "battery_level",
    "frontlight",
    "warmth",
    "progress_percent",
    "current_page",
    "total_pages",
    "pages_left",
    "pages_left_chapter",
    "time_to_finish_book_min",
    "time_to_finish_chapter_min",
    "reading_speed_pph",
    "reading_time_today_min",
    "pages_read_today",
    "session_time_min",
    "total_time_min",
    "annotations_count",
    "highlights_count",
    "notes_count",
)
TEXT_FIELDS = (
    "device_model",
    "book_title",
    "book_author",
    "book_series",
    "book_format",
    "book_language",
    "chapter",
    "koreader_version",
    "last_seen",
)

# The webhook is the trust boundary: whatever passes this becomes entity state and
# is saved to disk. Keys it doesn't know are kept (Snapshot.extra), null means absent.
PAYLOAD_SCHEMA = vol.Schema(
    {
        **{vol.Optional(key): vol.Any(None, bool) for key in BOOL_FIELDS},
        **{vol.Optional(key): vol.Any(None, _number) for key in NUMBER_FIELDS},
        **{vol.Optional(key): vol.Any(None, _text) for key in TEXT_FIELDS},
        # Not a pykoreader field: our fork of the plugin sends the top of the
        # reader's frontlight scale, for the slider (number.py).
        vol.Optional("frontlight_max"): vol.Any(None, _number),
        # Not pykoreader fields either: what our fork of the plugin learned from the
        # reader's AppStore plugin about pending plugin updates (sensor.py).
        vol.Optional("plugin_updates"): vol.Any(None, _number),
        vol.Optional("plugin_updates_checked"): vol.Any(None, _number),
        vol.Optional("plugin_updates_failed"): vol.Any(None, _number),
        vol.Optional("plugin_updates_at"): vol.Any(None, _text),
        vol.Optional("plugin_update_list"): vol.Any(None, _plugin_list),
        # What the reader holds for the realtime link right now (realtime.py).
        vol.Optional("realtime"): vol.Any(None, vol.In(TRANSPORTS)),
    },
    extra=vol.ALLOW_EXTRA,
)

PLATFORMS = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.NUMBER,
    Platform.SWITCH,
    Platform.BUTTON,
    Platform.NOTIFY,
]

# Optional: which KOReader devices get the command. Omitted = every reader.
TARGET = {vol.Optional(ATTR_DEVICE_ID): vol.All(cv.ensure_list, [cv.string])}

SHOW_MESSAGE_SCHEMA = vol.Schema(
    {
        **TARGET,
        vol.Required(ATTR_MESSAGE): cv.string,
        vol.Optional(ATTR_TIMEOUT): vol.All(vol.Coerce(int), vol.Range(min=1, max=120)),
    }
)

GO_TO_PAGE_SCHEMA = vol.Schema(
    {
        **TARGET,
        vol.Required(ATTR_PAGE): vol.All(vol.Coerce(int), vol.Range(min=1)),
    }
)

GO_TO_PERCENTAGE_SCHEMA = vol.Schema(
    {
        **TARGET,
        vol.Required(ATTR_PERCENT): vol.All(
            vol.Coerce(float), vol.Range(min=0, max=100)
        ),
    }
)


@dataclass
class KOReaderRuntimeData:
    """Estado em memória de uma config entry."""

    snapshot: Snapshot | None = None
    queue: CommandQueue = field(default_factory=CommandQueue)
    last_update: datetime | None = None
    payload: dict | None = None
    store: Store | None = None
    link: RealtimeLink | None = None

    def stored_data(self) -> dict:
        """What is saved to disk: the last check-in, when it arrived, the queue."""
        return {
            "payload": self.payload,
            "last_update": self.last_update.isoformat() if self.last_update else None,
            "queue": self.queue.as_list(),
        }


def _store(hass: HomeAssistant, entry: ConfigEntry) -> Store:
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")


type KOReaderConfigEntry = ConfigEntry[KOReaderRuntimeData]


async def handle_webhook(
    entry: KOReaderConfigEntry,
    hass: HomeAssistant,
    webhook_id: str,
    request: web.Request,
) -> web.Response:
    """Recebe o snapshot do KOReader, guarda, atualiza entidades e devolve comandos."""
    link = entry.runtime_data.link
    if request.method == hdrs.METH_GET or "wait" in request.query:
        # The reader's held connection (see realtime.py), not a check-in. Only for a
        # real HTTP request: a cloudhook or one sent over the websocket can't be held.
        if link is None or not isinstance(request, web.Request):
            return web.Response(status=HTTPStatus.METHOD_NOT_ALLOWED)
        if request.method != hdrs.METH_GET:
            return await link.long_poll(request)
        if "text/event-stream" in request.headers.get(hdrs.ACCEPT, ""):
            return await link.stream(request)
        return web.Response(status=HTTPStatus.METHOD_NOT_ALLOWED)

    # content_length is missing on chunked posts, so the body is measured too.
    if (request.content_length or 0) > MAX_PAYLOAD_BYTES:
        return web.Response(status=HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
    body = await request.read()
    if len(body) > MAX_PAYLOAD_BYTES:
        return web.Response(status=HTTPStatus.REQUEST_ENTITY_TOO_LARGE)

    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        return web.Response(status=HTTPStatus.BAD_REQUEST)

    # Refused before anything is touched: the queue keeps its commands and the
    # saved check-in stays as it was. The reason goes back to the plugin's log.
    try:
        payload = PAYLOAD_SCHEMA(payload)
        # True for a moment only: not state, and not saved with the check-in.
        reader_holds = payload.pop("realtime", None)
        snapshot = parse_payload(payload)
    except (vol.Invalid, ValueError) as err:
        _LOGGER.warning("Refused a check-in for %s: %s", entry.title, err)
        return web.Response(status=HTTPStatus.UNPROCESSABLE_ENTITY, text=str(err))

    runtime = entry.runtime_data
    previous = runtime.snapshot
    runtime.snapshot = snapshot
    runtime.payload = payload
    runtime.last_update = dt_util.utcnow()
    if runtime.store is not None:
        runtime.store.async_delay_save(runtime.stored_data, SAVE_DELAY)
    _async_update_device(hass, entry, snapshot)
    _fire_transition_events(hass, entry, previous, snapshot)
    async_dispatcher_send(hass, signal_update(entry.entry_id))
    # Drained last, so nothing above can lose the commands.
    commands = runtime.queue.drain()
    if commands and runtime.store is not None:
        # Saved at once: after a crash, the reader must not get them a second time.
        runtime.store.async_delay_save(runtime.stored_data)
    reply: dict[str, object] = {"commands": commands}
    if link is not None:
        link.reported(reader_holds)
        link.checked_in()
        if link.offer is not None:
            reply["realtime"] = link.offer
    return web.json_response(reply)


@callback
def _async_update_device(
    hass: HomeAssistant, entry: KOReaderConfigEntry, snapshot: Snapshot
) -> None:
    """Reflete model/sw_version do snapshot no device registry (mudanças vêm depois do setup)."""
    if not (snapshot.device_model or snapshot.koreader_version):
        return
    registry = dr.async_get(hass)
    device = registry.async_get_device_by_identifier((DOMAIN, entry.entry_id), entry.entry_id)
    if device is None:
        return
    kwargs: dict[str, str] = {}
    if snapshot.device_model and device.model != snapshot.device_model:
        kwargs["model"] = snapshot.device_model
    if snapshot.koreader_version and device.sw_version != snapshot.koreader_version:
        kwargs["sw_version"] = snapshot.koreader_version
    if kwargs:
        registry.async_update_device(device.id, **kwargs)


@callback
def _fire_transition_events(
    hass: HomeAssistant,
    entry: KOReaderConfigEntry,
    previous: Snapshot | None,
    current: Snapshot,
) -> None:
    """Dispara eventos no barramento conforme o estado muda entre snapshots."""
    fired: list[str] = []

    if previous is not None:
        if not previous.reading and current.reading:
            fired.append(EVENT_SESSION_STARTED)
        elif previous.reading and not current.reading:
            fired.append(EVENT_SESSION_ENDED)

        if (
            previous.book_title
            and current.book_title
            and previous.book_title != current.book_title
        ):
            fired.append(EVENT_BOOK_CHANGED)
    elif not previous and current.reading:
        fired.append(EVENT_SESSION_STARTED)

    # Progress and annotation counts belong to a book: comparing them with the
    # check-in before only means something when both are about the same book and
    # the earlier one had a value. (No title on either side counts as the same.)
    if previous is not None and previous.book_title == current.book_title:
        if (
            current.progress_percent is not None
            and previous.progress_percent is not None
            and previous.progress_percent < 100 <= current.progress_percent
        ):
            fired.append(EVENT_BOOK_FINISHED)

        if (
            current.annotations_count is not None
            and previous.annotations_count is not None
            and current.annotations_count > previous.annotations_count
        ):
            fired.append(EVENT_HIGHLIGHT_ADDED)

    if not fired:
        return

    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, entry.entry_id), entry.entry_id
    )
    device_id = device.id if device else None
    for event_type in fired:
        hass.bus.async_fire(
            EVENT_KOREADER,
            {
                ATTR_EVENT_TYPE: event_type,
                ATTR_DEVICE_ID: device_id,
                "entry_id": entry.entry_id,
            },
        )


async def async_setup_entry(hass: HomeAssistant, entry: KOReaderConfigEntry) -> bool:
    """Configura uma entry: webhook + plataformas + serviço."""
    runtime = KOReaderRuntimeData(store=_store(hass, entry))
    # Restored before the platforms load, so entities and the device's model start
    # from the last check-in instead of unavailable.
    stored = await runtime.store.async_load()
    if not isinstance(stored, dict):
        stored = {}
    # Commands queued before a restart are still owed to the reader. One-shot
    # commands keep the time they were queued at, so they still expire.
    runtime.queue.restore(stored.get("queue"))
    # A restart doesn't unload entries, so every queued command schedules a save.
    runtime.link = RealtimeLink(hass, entry.entry_id, lambda: len(runtime.queue) > 0)

    def _command_queued() -> None:
        runtime.store.async_delay_save(runtime.stored_data, SAVE_DELAY)
        runtime.link.ring()

    runtime.queue.on_add = _command_queued
    if stored.get("payload") is not None:
        try:
            # Checked like a new check-in: a file from before the check existed
            # may hold values that would stop entities from loading.
            runtime.payload = PAYLOAD_SCHEMA(stored["payload"])
            runtime.snapshot = parse_payload(runtime.payload)
            runtime.last_update = dt_util.parse_datetime(stored.get("last_update") or "")
        except (vol.Invalid, TypeError, ValueError):
            _LOGGER.warning("Ignoring the saved KOReader check-in: it no longer parses")
            runtime.snapshot = runtime.payload = runtime.last_update = None
    entry.runtime_data = runtime

    @callback
    def _stopping(_event: object) -> None:
        # A restart doesn't unload entries, and a held connection would make it wait.
        runtime.link.stop()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _stopping)
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # After the platforms: the realtime switch has its remembered state by now, so a
    # reader that asks for its connection during a start isn't told "switched off".
    webhook.async_register(
        hass,
        DOMAIN,
        entry.title,
        entry.data[CONF_WEBHOOK_ID],
        partial(handle_webhook, entry),
        allowed_methods=(hdrs.METH_POST, hdrs.METH_PUT, hdrs.METH_GET),
    )

    _async_register_services(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: KOReaderConfigEntry) -> bool:
    """Descarrega uma entry."""
    webhook.async_unregister(hass, entry.data[CONF_WEBHOOK_ID])
    runtime = entry.runtime_data
    if runtime.link is not None:
        runtime.link.stop()
    if runtime.store is not None:
        # A delayed save only flushes at HA shutdown; a reload must not lose it.
        await runtime.store.async_save(runtime.stored_data())
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove the webhook (cloudhook) and the saved check-in."""
    await config_entry_flow.webhook_async_remove_entry(hass, entry)
    await _store(hass, entry).async_remove()


@callback
def _async_register_services(hass: HomeAssistant) -> None:
    """Registra os serviços koreader.show_message e koreader.go_to_page (uma vez)."""
    if hass.services.has_service(DOMAIN, SERVICE_SHOW_MESSAGE):
        return

    def _targets(call: ServiceCall) -> list[KOReaderConfigEntry]:
        """Loaded entries the call is for: those of its device_id(s), else all."""
        entries = [
            entry
            for entry in hass.config_entries.async_entries(DOMAIN)
            if entry.state is ConfigEntryState.LOADED
        ]
        if ATTR_DEVICE_ID not in call.data:
            return entries
        registry = dr.async_get(hass)
        wanted: set[str] = set()
        for device_id in call.data[ATTR_DEVICE_ID]:
            device = registry.async_get(device_id)
            loaded = {e.entry_id for e in entries}
            if device is None or device.config_entry_id not in loaded:
                raise ServiceValidationError(f"{device_id} is not a loaded KOReader device")
            wanted.add(device.config_entry_id)
        return [entry for entry in entries if entry.entry_id in wanted]

    async def _show_message(call: ServiceCall) -> None:
        for entry in _targets(call):
            entry.runtime_data.queue.add(
                kcmd.show_message(call.data[ATTR_MESSAGE], call.data.get(ATTR_TIMEOUT))
            )

    async def _go_to_page(call: ServiceCall) -> None:
        page = call.data[ATTR_PAGE]
        for entry in _targets(call):
            entry.runtime_data.queue.add(kcmd.goto_page(page))

    async def _go_to_percentage(call: ServiceCall) -> None:
        percent = call.data[ATTR_PERCENT]
        queued = False
        for entry in _targets(call):
            snapshot = entry.runtime_data.snapshot
            total_pages = None if snapshot is None else snapshot.total_pages
            if not total_pages:
                continue
            page = max(1, round(percent / 100 * total_pages))
            entry.runtime_data.queue.add(kcmd.goto_page(page))
            queued = True
        if not queued:
            raise ServiceValidationError(
                "KOReader não tem total de páginas conhecido ainda; "
                "aguarde um check-in ou use go_to_page."
            )

    hass.services.async_register(
        DOMAIN, SERVICE_SHOW_MESSAGE, _show_message, schema=SHOW_MESSAGE_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, SERVICE_GO_TO_PAGE, _go_to_page, schema=GO_TO_PAGE_SCHEMA
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_GO_TO_PERCENTAGE,
        _go_to_percentage,
        schema=GO_TO_PERCENTAGE_SCHEMA,
    )

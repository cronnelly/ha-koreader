<p align="center">
  <img src="custom_components/koreader/brand/logo@2x.png" alt="KOReader" height="128">
</p>

# KOReader — Home Assistant Integration

> **This is a fork** of [hudsonbrendon/ha-koreader](https://github.com/hudsonbrendon/ha-koreader). It adds, on top of upstream `main`:
> - **More than one KOReader device** (upstream [PR #4](https://github.com/hudsonbrendon/ha-koreader/pull/4)), **each with its own name**, asked for at setup. The name becomes the device's name and the start of its entity IDs.
> - **The last check-in survives a Home Assistant restart**: sensors keep their values and the device keeps its model instead of going unavailable until the next check-in.
> - **`show_message`, `go_to_page` and `go_to_percentage` take an optional `device_id`**, so a command can go to one reader instead of all of them.
> - **Check-ins are checked before use**: one with a wrong type is refused with a 422 naming the field, instead of crashing the handler or breaking a sensor. Posts over 64 KiB are refused.
> - **No false events**: `book_finished` and `highlight_added` fire only when the check-in before was about the same book.
> - **Queued commands survive a Home Assistant restart** (they used to be lost).
> - **One-shot commands expire**: page and chapter turns, page jumps, bookmark, suspend and restart are dropped if the reader doesn't check in within 15 minutes. Settings and messages still wait for the next check-in, however late.
> - **The frontlight slider ends at the reader's own top level** (24 or 25 on a Kindle, 100 on a Kobo) when the plugin sends it; that needs [our fork of the plugin](https://github.com/cronnelly/hatelemetry.koplugin).
> - **Check plugin updates button**: has the reader run that check online at its next check-in, without waiting for its own schedule. Needs our fork of the plugin, v0.5.3 or later; other plugins skip the command.
> - **Plugin updates sensor**: how many of the reader's plugins have an update waiting, with their names, as the reader's [AppStore plugin](https://github.com/omer-faruq/appstore.koplugin) sees it. Needs [our fork of the plugin](https://github.com/cronnelly/hatelemetry.koplugin) and AppStore on the reader; unknown otherwise.
> - **Realtime link (from v0.10.0, experimental):** a switch per reader, off by default. While it is on, the reader may hold one connection open to its webhook (server-sent events, or a long poll where those don't get through), and Home Assistant rings over it when a command is queued, so the command arrives in about a second and not at the next timed check-in. Timed check-ins go on as before. A diagnostic sensor, *Realtime transport*, shows `sse`, `long_poll` or `off`. A reader that says in a check-in that it holds nothing (`"realtime": "off"`) ends a stream Home Assistant still believes in: behind a proxy, Home Assistant isn't told when a reader leaves. While Home Assistant starts, the webhook answers only once the switch has its remembered state, so a reader that asks early is not told "switched off". It needs our fork of the plugin, [cronnelly/hatelemetry.koplugin](https://github.com/cronnelly/hatelemetry.koplugin) v0.6.0 or later; without it nothing changes.
> - **Status turns off exactly 15 minutes after the last check-in**, not up to 15 minutes later.
> - **No deprecated device registry calls** (the ones Home Assistant removes in 2027).
>
> Install it in HACS as a custom repository: `https://github.com/cronnelly/ha-koreader`, category *Integration*.

[![Tests](https://github.com/cronnelly/ha-koreader/actions/workflows/tests.yml/badge.svg)](https://github.com/cronnelly/ha-koreader/actions/workflows/tests.yml)
[![Hassfest](https://github.com/cronnelly/ha-koreader/actions/workflows/hassfest.yml/badge.svg)](https://github.com/cronnelly/ha-koreader/actions/workflows/hassfest.yml)
[![HACS](https://github.com/cronnelly/ha-koreader/actions/workflows/validate.yml/badge.svg)](https://github.com/cronnelly/ha-koreader/actions/workflows/validate.yml)
[![Release](https://img.shields.io/github/v/release/cronnelly/ha-koreader?sort=semver)](https://github.com/cronnelly/ha-koreader/releases)
[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/)
[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-2026.10.0%2B-18BCF2?logo=homeassistant&logoColor=white)](https://www.home-assistant.io/)
[![License](https://img.shields.io/github/license/cronnelly/ha-koreader)](LICENSE)

Native Home Assistant integration for **KOReader** running on a Kindle (or any KOReader
device). It ingests reading and device **telemetry** and lets you **control the device**
— frontlight, warmth, wifi, page turns, on-screen messages and more — straight from
Home Assistant.

Companion KOReader plugin: **[hatelemetry.koplugin](https://github.com/cronnelly/hatelemetry.koplugin)**
— sends the telemetry snapshot and applies the commands on the device.

## How it works

On each check-in (sleep/wake, opening or closing a book, or a periodic loop) the plugin
posts a snapshot to this integration's webhook. The integration exposes every entity
below and sends control commands back to the device in the webhook response.

> **e-ink note:** commands only reach the device on its next check-in with WiFi on —
> they are not instant while the screen is off.

## Installation (HACS)

[![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=cronnelly&repository=ha-koreader&category=integration)
[![Add integration](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=koreader)

1. HACS → Integrations → ⋮ → **Custom repositories**
2. Add `https://github.com/cronnelly/ha-koreader` as type **Integration**
3. Install **KOReader** and restart Home Assistant
4. Settings → Devices & Services → **Add integration** → **KOReader**
5. Give the reader a name (for example `KOReader Ana`) and confirm — Home Assistant shows
   the **webhook URL**. Copy the id at the end of it.

Repeat steps 4 and 5 for every reader. The name becomes the device's name and the start
of its entity IDs (`sensor.koreader_ana_battery`); the tables below show the IDs of a
reader left at the default name, `KOReader`. Two readers can't share a name.

## Plugin setup

Install **[hatelemetry.koplugin](https://github.com/cronnelly/hatelemetry.koplugin)**
on the device (copy the folder into `koreader/plugins/`), then edit its `ha_config.lua`:
set `webhook_id` to the copied id, and `host` / `port` / `https` to your Home Assistant's
address.

Restart KOReader to load the plugin. Use **Tools → HA Telemetry → Test connection** to verify.

## Sensors

| Entity | Description |
|---|---|
| `sensor.koreader_battery` | Battery level (%) |
| `sensor.koreader_book_title` | Current book title |
| `sensor.koreader_book_author` | Current book author |
| `sensor.koreader_book_series` | Book series / collection |
| `sensor.koreader_book_format` | File format (EPUB, PDF, …) |
| `sensor.koreader_book_language` | Book language |
| `sensor.koreader_chapter` | Current chapter |
| `sensor.koreader_progress` | Reading progress (%) |
| `sensor.koreader_current_page` | Current page |
| `sensor.koreader_total_pages` | Total pages |
| `sensor.koreader_pages_left` | Pages left in the book |
| `sensor.koreader_pages_left_in_chapter` | Pages left in the current chapter |
| `sensor.koreader_time_to_finish_book` | Estimated time to finish the book (min) |
| `sensor.koreader_time_to_finish_chapter` | Estimated time to finish the chapter (min) |
| `sensor.koreader_reading_speed` | Reading speed (pages/h) |
| `sensor.koreader_reading_time_today` | Reading time today (min) |
| `sensor.koreader_pages_read_today` | Pages read today |
| `sensor.koreader_session_time` | Current session time (min) |
| `sensor.koreader_total_reading_time` | Lifetime reading time for the book (min) |
| `sensor.koreader_annotations` | Number of highlights / notes (combined) |
| `sensor.koreader_highlights` | Highlights only |
| `sensor.koreader_notes` | Notes only |
| `sensor.koreader_last_check_in` | Timestamp of the last telemetry check-in (HA clock) |
| `sensor.koreader_estimated_finish_date` | Projected finish date/time at the current pace |
| `sensor.koreader_plugin_updates` | Installed plugins with an update waiting, checked every few days by the reader (3 by default, set in the plugin's menu). Attributes: `plugins` (each with `name`, and `installed` / `available` version where known), `checked` (plugins asked about), `failed` (lookups GitHub did not answer: the count may then be too low), `checked_at`. Unknown without the AppStore plugin on the reader or with upstream's plugin. |
| `sensor.koreader_realtime_transport` | Experimental: how the reader holds its connection right now, `sse`, `long_poll` or `off` (diagnostic) |

## Binary sensors

| Entity | Description |
|---|---|
| `binary_sensor.koreader_reading` | Reading / book open |
| `binary_sensor.koreader_charging` | Device charging |
| `binary_sensor.koreader_status` | Connectivity — `on` for 15 minutes after each check-in, then `off` |

## Controls

| Entity | Description |
|---|---|
| `number.koreader_frontlight` | Frontlight brightness, in the reader's own levels (0–24 on a Kindle, 0–100 on a Kobo). The slider ends at the reader's top level when the plugin sends it (`frontlight_max`, [our fork of the plugin](https://github.com/cronnelly/hatelemetry.koplugin)); otherwise it stays 0–100 and the reader caps what it gets |
| `number.koreader_warmth` | Frontlight warmth / color temperature (0–100 on every reader) |
| `switch.koreader_frontlight` | Frontlight on / off |
| `switch.koreader_wifi` | Wi-Fi on / off |
| `switch.koreader_dark_mode` | Night mode on / off (assumed state) |
| `switch.koreader_realtime_link` | Experimental: lets the reader hold a connection open so commands arrive at once; off by default |
| `button.koreader_next_page` | Turn to the next page |
| `button.koreader_previous_page` | Turn to the previous page |
| `button.koreader_next_chapter` | Jump to the next chapter |
| `button.koreader_previous_chapter` | Jump to the previous chapter |
| `button.koreader_toggle_bookmark` | Bookmark the current page |
| `button.koreader_refresh_screen` | Refresh the e-ink screen |
| `button.koreader_suspend` | Put the device to sleep |
| `button.koreader_restart` | Restart KOReader |
| `button.koreader_check_plugin_updates` | Check plugin updates online at the reader's next check-in; the result arrives in `sensor.koreader_plugin_updates`. Waits for a sleeping reader; pressed twice, it is queued once |
| `button.koreader_force_sync` | Force a sync / check-in |
| `notify.koreader_notify` | Notify target — push text to the device screen via `notify.send_message` |

Commands wait in Home Assistant until the reader's next check-in. The page, chapter,
bookmark, suspend and restart buttons, `go_to_page` and `go_to_percentage` only apply
if that check-in comes within 15 minutes; later, they are dropped. Frontlight, warmth,
Wi-Fi, dark mode, messages, refresh and sync wait as long as it takes.

## Services

| Service | Description | Fields |
|---|---|---|
| `koreader.show_message` | Queue a message to show on the device screen | `message` (required), `timeout` (optional, 1–120 s) |
| `koreader.go_to_page` | Queue a jump to a specific page | `page` (required, ≥ 1) |
| `koreader.go_to_percentage` | Queue a jump to a percentage of the book (needs known total pages) | `percent` (required, 0–100) |

## Events & device triggers

On telemetry transitions the integration fires a `koreader_event` bus event (also
surfaced as **device triggers** in the automation UI), carrying `type`, `device_id`
and `entry_id`:

| Type | Fires when |
|---|---|
| `session_started` | The device starts reading |
| `session_ended` | The device stops reading |
| `book_finished` | Progress reaches 100% |
| `book_changed` | The open book title changes |
| `highlight_added` | The annotation count increases |

## Diagnostics

Download diagnostics from the device page (⋮ → **Download diagnostics**) to get the
last snapshot, last check-in time, and any pending commands.

## Architecture

The KOReader protocol logic — telemetry snapshot model, command builders, and the
coalescing command queue — lives in a standalone, Home-Assistant-agnostic Python
package: **[pykoreader](https://github.com/hudsonbrendon/pykoreader)** ([PyPI](https://pypi.org/project/pykoreader/)).
This integration depends on it (declared in `manifest.json` `requirements`, installed
automatically by Home Assistant) and only contains the Home Assistant glue: entities,
config flow, the webhook endpoint, services, and the dashboard. Parsing a webhook body
into a typed `Snapshot` and building/queuing device commands are all handled by
`pykoreader`.

## Dashboard

A ready-to-use Lovelace dashboard is included at
[`docs/home-assistant/dashboard.yaml`](docs/home-assistant/dashboard.yaml).

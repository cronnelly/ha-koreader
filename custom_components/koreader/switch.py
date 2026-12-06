"""Switch: liga/desliga o WiFi e o frontlight do Kindle."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import STATE_ON, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from pykoreader import commands as kcmd

from .entity import KOReaderEntity


async def async_setup_entry(
    hass: HomeAssistant, entry, async_add_entities: AddEntitiesCallback
) -> None:
    async_add_entities(
        [
            KOReaderWifiSwitch(entry),
            KOReaderFrontlightSwitch(entry),
            KOReaderDarkModeSwitch(entry),
            KOReaderRealtimeLinkSwitch(entry),
        ]
    )


class KOReaderWifiSwitch(KOReaderEntity, SwitchEntity):
    _attr_name = "WiFi"
    _attr_icon = "mdi:wifi"

    def __init__(self, entry) -> None:
        super().__init__(entry)
        self._attr_unique_id = f"{entry.entry_id}_wifi"

    @property
    def available(self) -> bool:
        return True

    @property
    def is_on(self) -> bool:
        snapshot = self._snapshot
        return bool(snapshot is not None and snapshot.wifi_connected)

    async def async_turn_on(self, **kwargs: Any) -> None:
        self._entry.runtime_data.queue.add(kcmd.set_wifi(True))

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._entry.runtime_data.queue.add(kcmd.set_wifi(False))


class KOReaderFrontlightSwitch(KOReaderEntity, SwitchEntity):
    _attr_name = "Frontlight"
    _attr_icon = "mdi:lightbulb"

    def __init__(self, entry) -> None:
        super().__init__(entry)
        self._attr_unique_id = f"{entry.entry_id}_frontlight_power"

    @property
    def available(self) -> bool:
        return True

    @property
    def is_on(self) -> bool:
        snapshot = self._snapshot
        return bool(snapshot is not None and snapshot.frontlight_on)

    async def async_turn_on(self, **kwargs: Any) -> None:
        self._entry.runtime_data.queue.add(kcmd.set_frontlight_power(True))

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._entry.runtime_data.queue.add(kcmd.set_frontlight_power(False))


class KOReaderDarkModeSwitch(KOReaderEntity, SwitchEntity):
    """Night mode. The device sends no feedback, so the state is assumed."""

    _attr_name = "Dark mode"
    _attr_icon = "mdi:theme-light-dark"
    _attr_assumed_state = True

    def __init__(self, entry) -> None:
        super().__init__(entry)
        self._attr_unique_id = f"{entry.entry_id}_dark_mode"
        self._attr_is_on = False

    @property
    def available(self) -> bool:
        return True

    async def async_turn_on(self, **kwargs: Any) -> None:
        self._entry.runtime_data.queue.add(kcmd.set_dark_mode(True))
        self._attr_is_on = True
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._entry.runtime_data.queue.add(kcmd.set_dark_mode(False))
        self._attr_is_on = False
        self.async_write_ha_state()


class KOReaderRealtimeLinkSwitch(KOReaderEntity, SwitchEntity, RestoreEntity):
    """Lets the reader hold a connection open, so commands reach it at once.

    A setting kept in Home Assistant, off by default. While on, every check-in's
    reply offers the connection; turning it off ends the one that is held.
    """

    _attr_name = "Realtime link"
    _attr_icon = "mdi:lightning-bolt-outline"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry) -> None:
        super().__init__(entry)
        self._attr_unique_id = f"{entry.entry_id}_realtime_link"

    @property
    def available(self) -> bool:
        return True

    @property
    def is_on(self) -> bool:
        return self._entry.runtime_data.link.enabled

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state == STATE_ON:
            self._entry.runtime_data.link.set_enabled(True)

    async def async_turn_on(self, **kwargs: Any) -> None:
        self._entry.runtime_data.link.set_enabled(True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._entry.runtime_data.link.set_enabled(False)
        self.async_write_ha_state()


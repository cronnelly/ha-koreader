"""Binary sensors do KOReader."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.util import dt as dt_util
from pykoreader import Snapshot

from .const import CONNECTIVITY_TIMEOUT
from .entity import KOReaderEntity


@dataclass(frozen=True, kw_only=True)
class KOReaderBinarySensorEntityDescription(BinarySensorEntityDescription):
    value_fn: Callable[[Snapshot], bool | None]


BINARY_SENSORS: tuple[KOReaderBinarySensorEntityDescription, ...] = (
    KOReaderBinarySensorEntityDescription(
        key="reading",
        name="Reading",
        icon="mdi:book-open-variant",
        value_fn=lambda s: s.reading,
    ),
    KOReaderBinarySensorEntityDescription(
        key="charging",
        name="Charging",
        device_class=BinarySensorDeviceClass.BATTERY_CHARGING,
        value_fn=lambda s: s.is_charging,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry, async_add_entities: AddEntitiesCallback
) -> None:
    entities: list[BinarySensorEntity] = [
        KOReaderBinarySensor(entry, desc) for desc in BINARY_SENSORS
    ]
    entities.append(KOReaderConnectivity(entry))
    async_add_entities(entities)


class KOReaderBinarySensor(KOReaderEntity, BinarySensorEntity):
    entity_description: KOReaderBinarySensorEntityDescription

    def __init__(self, entry, description: KOReaderBinarySensorEntityDescription) -> None:
        super().__init__(entry)
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"

    @property
    def is_on(self) -> bool | None:
        snapshot = self._snapshot
        if snapshot is None:
            return None
        return self.entity_description.value_fn(snapshot)


class KOReaderConnectivity(KOReaderEntity, BinarySensorEntity):
    """On for CONNECTIVITY_TIMEOUT after a check-in, then off.

    E-ink readers sleep, so this is always available: on/off itself says whether
    the reader is in touch. It turns off at the moment the last check-in becomes
    too old, with no new check-in needed.
    """

    _attr_name = "Status"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    def __init__(self, entry) -> None:
        super().__init__(entry)
        self._attr_unique_id = f"{entry.entry_id}_connectivity"
        self._cancel_recheck: CALLBACK_TYPE | None = None

    @property
    def available(self) -> bool:
        return True

    @property
    def is_on(self) -> bool:
        last = self._entry.runtime_data.last_update
        if last is None:
            return False
        return dt_util.utcnow() - last < CONNECTIVITY_TIMEOUT

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._async_cancel_recheck)
        # A check-in restored at start-up counts too.
        self._async_schedule_recheck()

    @callback
    def _handle_update(self) -> None:
        self._async_schedule_recheck()
        super()._handle_update()

    @callback
    def _async_cancel_recheck(self) -> None:
        if self._cancel_recheck is not None:
            self._cancel_recheck()
            self._cancel_recheck = None

    @callback
    def _async_schedule_recheck(self) -> None:
        """Write the state again at the moment the last check-in gets too old."""
        self._async_cancel_recheck()
        last = self._entry.runtime_data.last_update
        if last is None or (due := last + CONNECTIVITY_TIMEOUT) <= dt_util.utcnow():
            return

        @callback
        def _recheck(_now: datetime) -> None:
            self._cancel_recheck = None
            self.async_write_ha_state()

        self._cancel_recheck = async_track_point_in_utc_time(self.hass, _recheck, due)

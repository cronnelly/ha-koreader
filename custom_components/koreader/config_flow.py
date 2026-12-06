"""Config flow da integração KOReader (webhook)."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import SOURCE_RECONFIGURE, ConfigFlowResult
from homeassistant.const import CONF_NAME
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import config_entry_flow
from homeassistant.helpers import device_registry as dr
from homeassistant.util import slugify

from .const import DEFAULT_NAME, DOMAIN


class KOReaderFlow(config_entry_flow.WebhookFlowHandler, domain=DOMAIN):
    """Home Assistant's webhook flow, plus a name for each reader.

    The name becomes the device's name, and so the start of its entity IDs.
    Without it every reader was "KOReader" and the second one's IDs ended in _2.
    """

    def __init__(self) -> None:
        super().__init__(
            DOMAIN,
            DEFAULT_NAME,
            {"docs_url": "https://github.com/cronnelly/ha-koreader"},
            allow_multiple=True,
        )

    def _names_in_use(self) -> set[str]:
        """Names of the readers already set up, as they appear in entity IDs."""
        devices = dr.async_get(self.hass)
        names = set()
        for entry in self._async_current_entries():
            device = devices.async_get_device_by_identifier(
                (DOMAIN, entry.entry_id), entry.entry_id
            )
            name = device and (device.name_by_user or device.name)
            names.add(slugify(name or entry.data.get(CONF_NAME, DEFAULT_NAME)))
        return names

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        # Reconfigure only renews the webhook: the reader keeps its name.
        if self.source == SOURCE_RECONFIGURE:
            return await super().async_step_user(user_input)

        errors = {}
        if user_input is not None:
            name = user_input.get(CONF_NAME, "").strip() or DEFAULT_NAME
            if slugify(name) in self._names_in_use():
                errors[CONF_NAME] = "name_exists"
            else:
                self._title = name
                result = await super().async_step_user(user_input)
                if result["type"] is FlowResultType.CREATE_ENTRY:
                    result["data"][CONF_NAME] = name
                return result

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_NAME, default=DEFAULT_NAME): str}),
            errors=errors,
        )

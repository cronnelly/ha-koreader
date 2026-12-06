"""Each reader gets its own name at setup; readers set up before that keep theirs."""

import sys
import types

import pytest
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_NAME, CONF_WEBHOOK_ID
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.koreader.const import DOMAIN


@pytest.fixture(autouse=True)
async def _flow_can_run(hass: HomeAssistant, monkeypatch) -> None:
    """The webhook flow needs an external URL and imports the cloud component."""
    await hass.config.async_update(
        external_url="https://example.com", internal_url="https://example.com"
    )
    if "homeassistant.components.cloud" not in sys.modules:
        cloud_stub = types.ModuleType("homeassistant.components.cloud")
        cloud_stub.async_active_subscription = lambda hass: False
        cloud_stub.async_create_cloudhook = None
        cloud_stub.async_get_or_create_cloudhook = None
        cloud_stub.async_is_connected = lambda hass: False
        monkeypatch.setitem(sys.modules, "homeassistant.components.cloud", cloud_stub)


async def _start(hass: HomeAssistant) -> dict:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "user"
    return result


def _device(hass: HomeAssistant, entry) -> dr.DeviceEntry:
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return device


async def test_the_form_asks_for_a_name_and_offers_koreader(hass: HomeAssistant) -> None:
    result = await _start(hass)
    (key,) = result["data_schema"].schema
    assert key == CONF_NAME
    assert key.default() == "KOReader"


async def test_a_named_reader_gets_its_name_on_the_device_and_in_entity_ids(
    hass: HomeAssistant,
) -> None:
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NAME: "  KOReader Lucía "}
    )
    await hass.async_block_till_done()

    assert result["type"] == FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.title == "KOReader Lucía"
    assert entry.data[CONF_NAME] == "KOReader Lucía"
    assert entry.data[CONF_WEBHOOK_ID]
    assert _device(hass, entry).name == "KOReader Lucía"
    assert hass.states.get("sensor.koreader_lucia_battery") is not None
    assert hass.states.get("button.koreader_lucia_suspend") is not None


async def test_two_readers_set_up_in_a_row_cannot_share_a_name(hass: HomeAssistant) -> None:
    """They used to both be "KOReader", the second with entity IDs ending in _2."""
    first = await _start(hass)
    await hass.config_entries.flow.async_configure(first["flow_id"], {})
    await hass.async_block_till_done()

    second = await _start(hass)
    result = await hass.config_entries.flow.async_configure(second["flow_id"], {})
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {CONF_NAME: "name_exists"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NAME: "KOReader Mateo"}
    )
    await hass.async_block_till_done()
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert hass.states.get("sensor.koreader_battery") is not None
    assert hass.states.get("sensor.koreader_mateo_battery") is not None
    assert hass.states.get("sensor.koreader_battery_2") is None


async def test_a_blank_name_means_koreader(hass: HomeAssistant) -> None:
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_NAME: "   "})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["result"].title == "KOReader"


async def _existing_reader(hass: HomeAssistant, *, title: str, renamed_to: str | None) -> MockConfigEntry:
    """A reader set up by 0.7.1 or older: no name in its data, device called "KOReader"."""
    entry = MockConfigEntry(domain=DOMAIN, title=title, data={CONF_WEBHOOK_ID: "old_reader"})
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.entry_id)},
        name="KOReader",
        manufacturer="KOReader",
    )
    if renamed_to:
        dr.async_get(hass).async_update_device(device.id, name_by_user=renamed_to)
        er.async_get(hass).async_get_or_create(
            "sensor",
            DOMAIN,
            f"{entry.entry_id}_battery",
            config_entry=entry,
            device_id=device.id,
            suggested_object_id="koreader_papi_battery",
        )
    assert await async_setup_component(hass, "webhook", {})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_a_reader_renamed_by_hand_keeps_its_names_and_entity_ids(
    hass: HomeAssistant,
) -> None:
    """The live case: title and device renamed to "KOReader Papi", entity IDs too."""
    entry = await _existing_reader(hass, title="KOReader Papi", renamed_to="KOReader Papi")

    device = _device(hass, entry)
    assert device.name == "KOReader"
    assert device.name_by_user == "KOReader Papi"
    assert entry.title == "KOReader Papi"
    registry = er.async_get(hass)
    assert registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_battery") == (
        "sensor.koreader_papi_battery"
    )
    entities = er.async_entries_for_config_entry(registry, entry.entry_id)
    assert len(entities) > 30
    assert all(entity.unique_id.startswith(f"{entry.entry_id}_") for entity in entities)
    assert hass.states.get("sensor.koreader_battery") is None


async def test_a_reader_with_upstreams_default_title_keeps_its_names_and_entity_ids(
    hass: HomeAssistant,
) -> None:
    entry = await _existing_reader(hass, title="KOReader Webhook", renamed_to=None)

    assert _device(hass, entry).name == "KOReader"
    assert entry.title == "KOReader Webhook"
    assert hass.states.get("sensor.koreader_battery") is not None


@pytest.mark.parametrize("taken", ["KOReader Papi", "koreader  papi", "KOREADER_PAPI"])
async def test_a_name_another_reader_was_renamed_to_is_refused(
    hass: HomeAssistant, taken: str
) -> None:
    await _existing_reader(hass, title="KOReader Papi", renamed_to="KOReader Papi")

    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_NAME: taken})
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {CONF_NAME: "name_exists"}

    # "KOReader" itself is free: the old reader no longer goes by it.
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] == FlowResultType.CREATE_ENTRY


async def test_reconfigure_still_keeps_the_webhook_and_asks_for_no_name(
    hass: HomeAssistant,
) -> None:
    entry = await _existing_reader(hass, title="KOReader Papi", renamed_to="KOReader Papi")

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["data_schema"] is None

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_WEBHOOK_ID] == "old_reader"
    assert entry.title == "KOReader Papi"
    assert CONF_NAME not in entry.data


def test_every_language_has_the_new_form_texts() -> None:
    import json
    from pathlib import Path

    base = Path(__file__).parent.parent / "custom_components" / "koreader"
    files = [base / "strings.json", *sorted((base / "translations").glob("*.json"))]
    assert len(files) == 5
    for path in files:
        config = json.loads(path.read_text())["config"]
        assert config["step"]["user"]["data"]["name"], path.name
        assert config["step"]["user"]["data_description"]["name"], path.name
        assert config["error"]["name_exists"], path.name

"""Exercise the ViCare Extras setup flow without contacting Viessmann."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from PyViCare.PyViCareUtils import PyViCareInvalidCredentialsError
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ConfigEntryNotReady
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.vicare_extras import async_setup_entry
from custom_components.vicare_extras.const import DOMAIN

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("enable_custom_integrations")]


@pytest.fixture
def core(hass):
    entry = MockConfigEntry(domain="vicare", title="ViCare", data={})
    entry.add_to_hass(hass)
    entry.runtime_data = SimpleNamespace(client=SimpleNamespace(oauth_manager=Mock()))
    entry.mock_state(hass, ConfigEntryState.LOADED)
    return entry


async def start(hass):
    return await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})


async def test_core_setup(hass, core):
    with (
        patch("custom_components.vicare_extras.PyViCare") as api,
        patch.object(hass.config_entries, "async_setup", return_value=True),
    ):
        gateway, pump = Mock(), Mock()
        gateway.asAutoDetectDevice.return_value = object()
        gateway.getModel.return_value = "E3_TCU10_x13"
        pump.getModel.return_value = "E3_Vitocal"
        pump.asAutoDetectDevice.return_value.getSerial.return_value = "test-serial"
        api.return_value.devices = [gateway, pump]
        result = await start(hass)
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert result["data"] == {}
        assert result["result"].unique_id == "core_vicare_oauth"
        api.return_value.initWithExternalOAuth.assert_called_once_with(
            core.runtime_data.client.oauth_manager
        )
        api.return_value.initWithCredentials.assert_not_called()
        pump.asAutoDetectDevice.return_value.getSerial.assert_called_once()
        await hass.async_block_till_done()


async def test_core_loaded_while_password_form_open(hass):
    form = await start(hass)
    entry = MockConfigEntry(domain="vicare", title="ViCare", data={})
    entry.add_to_hass(hass)
    entry.runtime_data = SimpleNamespace(client=SimpleNamespace(oauth_manager=Mock()))
    entry.mock_state(hass, ConfigEntryState.LOADED)
    with (
        patch("custom_components.vicare_extras.config_flow.PyViCare") as legacy,
        patch("custom_components.vicare_extras.PyViCare") as api,
        patch.object(hass.config_entries, "async_setup", return_value=True),
    ):
        legacy.return_value.initWithCredentials.side_effect = PyViCareInvalidCredentialsError()
        api.return_value.devices = [Mock()]
        result = await hass.config_entries.flow.async_configure(
            form["flow_id"],
            {"email": "test@example.org", "password": "dummy", "client_id": "test"},
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY, result.get("errors")
        assert result["data"] == {}
        legacy.return_value.initWithCredentials.assert_not_called()
        await hass.async_block_till_done()


async def test_core_unavailable(hass, core):
    core.runtime_data.client.oauth_manager = None
    result = await start(hass)
    assert result["reason"] == "core_unavailable"


async def test_no_heating_device(hass, core):
    with patch("custom_components.vicare_extras.PyViCare") as api:
        api.return_value.devices = []
        result = await start(hass)
    assert result["reason"] == "cannot_connect"


@pytest.mark.parametrize("unique_id", ["core_vicare_oauth", "example@example.org"])
async def test_duplicate(hass, core, unique_id):
    MockConfigEntry(domain=DOMAIN, unique_id=unique_id).add_to_hass(hass)
    result = await start(hass)
    assert result["reason"] == "already_configured"


async def test_core_removed(hass):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="core_vicare_oauth", data={})
    entry.add_to_hass(hass)
    with pytest.raises(ConfigEntryNotReady):
        await async_setup_entry(hass, entry)


async def test_legacy_form(hass):
    result = await start(hass)
    assert result["type"] is FlowResultType.FORM
    assert set(result["data_schema"].schema) == {"email", "password", "client_id"}

"""ViCare Extras: DHW circulation pump and schedule control for Viessmann heat pumps."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

from PyViCare.PyViCare import PyViCare
from PyViCare.PyViCareUtils import (
    PyViCareInvalidCredentialsError,
    PyViCareRateLimitError,
)
import requests

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady

from .const import CONF_CLIENT_ID, PLATFORMS, TOKEN_FILENAME
from .coordinator import ViCareExtrasCoordinator
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)

ViCareExtrasConfigEntry = ConfigEntry[ViCareExtrasCoordinator]

CORE_DOMAIN = "vicare"
CORE_UNIQUE_ID = "core_vicare_oauth"


def _core_oauth_manager(hass: HomeAssistant):
    """The OAuth manager of a loaded core ViCare entry, or None.

    Since Home Assistant 2026.12 the core ViCare integration authenticates with
    OAuth2 (application credentials) and the shared client_id's redirect URI
    points at Home Assistant, so the legacy password flow (redirect
    vicare://oauth-callback/everest) is rejected. Riding on the core entry's
    session needs no password and keeps a single token owner (HA refreshes it).
    """
    for core_entry in hass.config_entries.async_entries(CORE_DOMAIN):
        if core_entry.state is not ConfigEntryState.LOADED:
            continue
        client = getattr(getattr(core_entry, "runtime_data", None), "client", None)
        manager = getattr(client, "oauth_manager", None)
        if manager is not None:
            return manager
    return None


def _login_and_pick_device(hass: HomeAssistant, data: Mapping[str, Any], oauth_manager=None):
    """Log in and return (device, serial, model) for the heating device.

    Accounts list gateway/communication modules alongside the heating device;
    pick by capability: the first device whose auto-detected class carries the
    DHW schedule methods (Gateway objects don't, HeatingDevice subclasses do).
    """
    vicare = PyViCare()
    if oauth_manager is not None:
        vicare.initWithExternalOAuth(oauth_manager)
    else:
        vicare.initWithCredentials(
            data[CONF_EMAIL],
            data[CONF_PASSWORD],
            data[CONF_CLIENT_ID],
            hass.config.path(TOKEN_FILENAME),
        )
    devices = vicare.devices
    if not devices:
        raise ConfigEntryNotReady("No devices found in ViCare account")

    device = None
    device_config = None
    for candidate in devices:
        detected = candidate.asAutoDetectDevice()
        if hasattr(detected, "getDomesticHotWaterCirculationSchedule"):
            device, device_config = detected, candidate
            break
    if device is None:
        models = [d.getModel() for d in devices]
        raise ConfigEntryNotReady(
            f"No heating device with DHW support found; account devices: {models}"
        )
    model = device_config.getModel()
    try:
        serial = device.getSerial()
    except Exception:  # noqa: BLE001 - serial is cosmetic; fall back to config id
        serial = device_config.getConfig().serial or device_config.device_id
    return device, str(serial), model


async def async_setup_entry(
    hass: HomeAssistant, entry: ViCareExtrasConfigEntry
) -> bool:
    """Set up ViCare Extras from a config entry."""
    oauth_manager = _core_oauth_manager(hass)
    if oauth_manager is None and (
        entry.unique_id == CORE_UNIQUE_ID or hass.config_entries.async_entries(CORE_DOMAIN)
    ):
        # The core ViCare entry exists but is still starting (or retrying): wait for it
        # rather than falling back to the password flow, which Viessmann now rejects.
        raise ConfigEntryNotReady("Waiting for the core ViCare integration to load")
    try:
        device, serial, model = await hass.async_add_executor_job(
            _login_and_pick_device, hass, entry.data, oauth_manager
        )
    except PyViCareInvalidCredentialsError as err:
        if oauth_manager is not None:
            raise ConfigEntryNotReady("Check authentication in core ViCare") from err
        raise ConfigEntryAuthFailed("Invalid ViCare credentials") from err
    except PyViCareRateLimitError as err:
        raise ConfigEntryNotReady(
            f"Viessmann API rate limit reached, resets at {err.limitResetDate}"
        ) from err
    except requests.exceptions.RequestException as err:
        raise ConfigEntryNotReady(f"Cannot reach Viessmann API: {err}") from err

    _LOGGER.debug(
        "ViCare Extras using device %s (serial %s) via %s",
        model, serial, "core ViCare OAuth" if oauth_manager else "password login",
    )

    coordinator = ViCareExtrasCoordinator(hass, entry, device, serial, model)
    await coordinator.async_load_backup()
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    async_setup_services(hass)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def _async_update_listener(
    hass: HomeAssistant, entry: ViCareExtrasConfigEntry
) -> None:
    """Reload on options change (scan interval)."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(
    hass: HomeAssistant, entry: ViCareExtrasConfigEntry
) -> bool:
    """Unload a config entry."""
    await entry.runtime_data.async_shutdown()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

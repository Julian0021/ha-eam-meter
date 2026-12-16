"""The EAM Meter integration."""

from __future__ import annotations

import asyncio
from datetime import timedelta
import logging
import math

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    CONF_PASSWORD,
    CONF_USERNAME,
    Platform,
    UnitOfEnergy,
)
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import EnergyConverter

from .const import (
    ATTR_CONFIG_ENTRY_ID,
    CONF_CONTRACT_ACCOUNT,
    CONF_DELIVERY_POINT,
    CONF_DELIVERY_POINT_NAME,
    CONF_ENTITY_ID,
    DOMAIN,
    MAIN_URL,
)
from .eam_api import (
    EamAuthError,
    EamFormClosedError,
    EamUncertainError,
    MeterForm,
    Readout,
    fetch_state,
    get_session_key,
    is_recorded,
    resolve_delivery_point,
    submit_readout,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

SERVICE_SUBMIT_READOUT = "submit_readout"
SERVICE_SUBMIT_SCHEMA = vol.Schema({vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string})

SCAN_INTERVAL = timedelta(hours=6)

# Seconds to wait before each check that the portal recorded a submission
CONFIRM_DELAYS = (0, 5, 15)

# A sensor that has not reported for longer may be stuck on an old reading
MAX_SENSOR_AGE = timedelta(hours=24)


def _error(key: str, **placeholders: str) -> HomeAssistantError:
    """Return a translated error."""
    return HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders=placeholders or None,
    )


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the service once for all config entries."""
    lock = asyncio.Lock()

    async def async_locked_submit(call: ServiceCall) -> None:
        """Submit a reading without overlapping with another call."""
        async with lock:
            await _async_submit_readout(hass, _get_entry(hass, call))

    async def async_submit(call: ServiceCall) -> None:
        """Handle the submit_readout service call."""
        # Cancelling the call, e.g. by restarting a script, cannot stop a request
        # that is being sent. Finish the submission, so that the lock is kept.
        await asyncio.shield(hass.async_create_task(async_locked_submit(call)))

    hass.services.async_register(
        DOMAIN, SERVICE_SUBMIT_READOUT, async_submit, schema=SERVICE_SUBMIT_SCHEMA
    )
    return True


def _get_entry(hass: HomeAssistant, call: ServiceCall) -> ConfigEntry:
    """Return the config entry that a service call is for."""
    entries = hass.config_entries.async_entries(DOMAIN, include_disabled=False)
    entry_id = call.data.get(ATTR_CONFIG_ENTRY_ID)
    if entry_id is not None:
        entries = [entry for entry in entries if entry.entry_id == entry_id]
    elif len(entries) > 1:
        raise _error("entry_required")

    if not entries or entries[0].state is not ConfigEntryState.LOADED:
        raise _error("entry_not_loaded")
    return entries[0]


async def _async_add_delivery_point(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Add the meter selection to entries that do not have one yet."""
    try:
        session_key = await hass.async_add_executor_job(
            get_session_key, MAIN_URL, entry.data[CONF_USERNAME], entry.data[CONF_PASSWORD]
        )
        # Keep the preselected delivery point, where readings were sent so far
        point, contract_account = await hass.async_add_executor_job(
            resolve_delivery_point, session_key, MAIN_URL, None
        )
    except EamAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except Exception as err:
        raise ConfigEntryNotReady(f"Could not determine the meter: {err}") from err

    hass.config_entries.async_update_entry(
        entry,
        data={
            **entry.data,
            CONF_DELIVERY_POINT: point.id,
            CONF_DELIVERY_POINT_NAME: point.label,
            CONF_CONTRACT_ACCOUNT: contract_account,
        },
    )


async def _async_fetch_state(
    hass: HomeAssistant, entry: ConfigEntry
) -> tuple[str, MeterForm, Readout | None]:
    """Log in and read the current state of the configured meter."""
    return await hass.async_add_executor_job(
        fetch_state,
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
        MAIN_URL,
        entry.data[CONF_DELIVERY_POINT],
        entry.data[CONF_CONTRACT_ACCOUNT],
    )


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up EAM Meter from a config entry."""
    if CONF_DELIVERY_POINT not in entry.data:
        await _async_add_delivery_point(hass, entry)

    async def async_update_data() -> Readout | None:
        """Fetch the newest reading from the portal."""
        try:
            return (await _async_fetch_state(hass, entry))[2]
        except EamAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except Exception as err:
            raise UpdateFailed(f"Error communicating with EAM portal: {err}") from err

    coordinator = DataUpdateCoordinator(
        hass,
        _LOGGER,
        config_entry=entry,
        name="EAM Meter",
        update_method=async_update_data,
        update_interval=SCAN_INTERVAL,
    )
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


def _get_entity_value(hass: HomeAssistant, entity_id: str | None) -> int:
    """Return the reading of the configured entity in whole kWh."""
    if not entity_id:
        raise _error("no_entity_configured")

    state = hass.states.get(entity_id)
    if not state:
        raise _error("entity_not_found", entity_id=entity_id)

    try:
        value = float(state.state)
    except ValueError as err:
        raise _error("invalid_readout_value", value=state.state) from err
    if not math.isfinite(value):
        raise _error("invalid_readout_value", value=state.state)

    unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
    if unit is None or unit not in EnergyConverter.VALID_UNITS:
        raise _error("invalid_unit", unit=str(unit))

    if (
        state.domain == "sensor"
        and dt_util.utcnow() - state.last_reported > MAX_SENSOR_AGE
    ):
        raise _error("stale_readout", entity_id=entity_id)

    value = EnergyConverter.convert(value, unit, UnitOfEnergy.KILO_WATT_HOUR)
    # Never report more than was used. round() only removes conversion errors.
    whole = math.floor(round(value, 3))
    if whole <= 0:
        raise _error("readout_must_be_positive")
    return whole


async def _async_submit_readout(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Check, submit and confirm the reading of a config entry."""
    coordinator: DataUpdateCoordinator[Readout | None] = entry.runtime_data
    value = _get_entity_value(hass, entry.data.get(CONF_ENTITY_ID))
    # Use one date throughout, as midnight may pass before the confirmation
    readout = Readout(dt_util.now().date(), value)

    try:
        # Check against the portal's current state, not the last update
        session_key, form, last = await _async_fetch_state(hass, entry)
        coordinator.async_set_updated_data(last)
        _check_readout(readout, last, form)

        _LOGGER.info("Submitting readout: %s kWh", value)
        await hass.async_add_executor_job(
            submit_readout,
            session_key,
            MAIN_URL,
            entry.data[CONF_DELIVERY_POINT],
            form,
            value,
            readout.date,
        )
    except HomeAssistantError:
        raise
    except EamUncertainError as err:
        _LOGGER.warning("No valid response to the submission, checking history: %s", err)
    except EamAuthError as err:
        entry.async_start_reauth(hass)
        raise _error("invalid_auth") from err
    except EamFormClosedError as err:
        raise _error("form_closed") from err
    except Exception as err:
        raise _error("submit_failed", error=str(err)) from err

    # The portal also answers HTTP 200 if it rejects a reading
    if not await _async_is_recorded(hass, entry, form, readout):
        raise _error("not_confirmed", value=str(value))

    _LOGGER.info("Portal recorded readout: %s kWh", value)
    coordinator.async_set_updated_data(readout)


def _check_readout(readout: Readout, last: Readout | None, form: MeterForm) -> None:
    """Raise an error if a reading must not be submitted."""
    if last is not None:
        if (last.date.year, last.date.month) == (readout.date.year, readout.date.month):
            raise _error(
                "already_submitted_this_month", date=last.date.strftime("%d.%m.%Y")
            )
        if last.date > readout.date:
            raise _error("submit_failed", error="The last readout is dated in the future")
        if readout.value <= last.value:
            raise _error(
                "readout_too_low",
                new_value=str(readout.value),
                last_value=str(last.value),
            )
    if not form.field_prefixes:
        raise _error("form_closed")
    if len(form.field_prefixes) > 1:
        raise _error("multiple_registers")
    if form.max_digits is not None and len(str(readout.value)) > form.max_digits:
        raise _error("invalid_readout_value", value=f"{readout.value} kWh")


async def _async_is_recorded(
    hass: HomeAssistant, entry: ConfigEntry, form: MeterForm, readout: Readout
) -> bool:
    """Return whether a submitted reading appears in the portal's history."""
    for delay in CONFIRM_DELAYS:
        await asyncio.sleep(delay)
        try:
            if await hass.async_add_executor_job(
                is_recorded,
                entry.data[CONF_USERNAME],
                entry.data[CONF_PASSWORD],
                MAIN_URL,
                entry.data[CONF_CONTRACT_ACCOUNT],
                form.meters,
                readout,
            ):
                return True
        except Exception as err:  # pylint: disable=broad-except
            _LOGGER.warning("Could not check the submitted readout: %s", err)
    return False

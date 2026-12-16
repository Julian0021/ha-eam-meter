"""The EAM Meter integration."""

from __future__ import annotations

import asyncio
import logging
import voluptuous as vol
from datetime import date, datetime

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.const import Platform, CONF_USERNAME, CONF_PASSWORD
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError

from .const import (
    CONF_CONTRACT_ACCOUNT,
    CONF_DELIVERY_POINT,
    CONF_DELIVERY_POINT_NAME,
    CONF_ENTITY_ID,
    DOMAIN,
    MAIN_URL,
)
from .eam_api import (
    get_last_readout,
    get_meter_form,
    get_session_key,
    post_readout,
    resolve_delivery_point,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR]

SERVICE_SUBMIT_READOUT = "submit_readout"

SERVICE_SUBMIT_SCHEMA = vol.Schema({})

# Seconds to wait before each check that the portal recorded a submission
CONFIRM_DELAYS = (0, 5, 15)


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


async def _async_confirm_readout(
    hass: HomeAssistant, entry: ConfigEntry, session_key: str, value: int
) -> dict | None:
    """Return the new reading once it appears in the portal's history."""
    expected = (value, date.today().strftime("%d.%m.%Y"))
    for delay in CONFIRM_DELAYS:
        await asyncio.sleep(delay)
        try:
            readout = await hass.async_add_executor_job(
                get_last_readout, session_key, MAIN_URL, entry.data[CONF_CONTRACT_ACCOUNT]
            )
        except Exception as err:
            _LOGGER.warning("Could not check the submitted readout: %s", err)
            continue
        if readout == expected:
            return {"value": readout[0], "date": readout[1]}
    return None


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up EAM Meter from a config entry."""
    if CONF_DELIVERY_POINT not in entry.data:
        await _async_add_delivery_point(hass, entry)

    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN].setdefault(entry.entry_id, {})
    hass.data[DOMAIN][entry.entry_id]["config"] = entry.data

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    async def async_submit_readout(call: ServiceCall) -> None:
        """Handle the submit_readout service call."""
        # Get the entity_id from config
        entity_id = entry.data.get(CONF_ENTITY_ID)

        if not entity_id:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="no_entity_configured"
            )

        state = hass.states.get(entity_id)

        if not state:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="entity_not_found",
                translation_placeholders={"entity_id": entity_id}
            )

        try:
            readout_value = round(float(state.state))
        except (ValueError, TypeError) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="invalid_readout_value",
                translation_placeholders={"value": str(state.state)}
            ) from err

        if readout_value <= 0:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="readout_must_be_positive"
            )

        # Check if readout value is greater than last readout
        coordinator = hass.data[DOMAIN][entry.entry_id].get("coordinator")
        if not coordinator:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="coordinator_not_found"
            )
        
        last_readout = coordinator.data.get("value")
        if last_readout and readout_value <= last_readout:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="readout_too_low",
                translation_placeholders={
                    "new_value": str(readout_value),
                    "last_value": str(last_readout)
                }
            )
        
        # Check if there was already a submission in the current month
        last_date_str = coordinator.data.get("date")
        if last_date_str:
            try:
                last_date = datetime.strptime(last_date_str, "%d.%m.%Y")
                current_date = datetime.now()
                
                if last_date.year == current_date.year and last_date.month == current_date.month:
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="already_submitted_this_month",
                        translation_placeholders={"date": last_date_str}
                    )
            except ValueError:
                _LOGGER.warning("Could not parse last submission date: %s", last_date_str)
            
        # Get credentials from config
        username = entry.data[CONF_USERNAME]
        password = entry.data[CONF_PASSWORD]

        try:
            # Step 1: Get session key
            _LOGGER.info("Getting session key for EAM meter")
            session_key = await hass.async_add_executor_job(
                get_session_key, MAIN_URL, username, password
            )

            # Step 2: Get metadata
            _LOGGER.info("Getting metadata for EAM meter")
            selected_read, field_prefix = await hass.async_add_executor_job(
                get_meter_form, session_key, MAIN_URL, entry.data[CONF_DELIVERY_POINT]
            )

            # Step 3: Post readout
            _LOGGER.info("Posting readout: %s kWh", readout_value)
            success = await hass.async_add_executor_job(
                post_readout,
                session_key,
                selected_read,
                field_prefix,
                readout_value,
                MAIN_URL,
            )

            if not success:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="post_failed"
                )

            # Step 4: The portal also answers HTTP 200 if it rejects a reading
            readout = await _async_confirm_readout(
                hass, entry, session_key, readout_value
            )
            if readout is None:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="not_confirmed",
                    translation_placeholders={"value": str(readout_value)}
                )

            _LOGGER.info("Portal recorded readout: %s kWh", readout_value)
            coordinator.async_set_updated_data(readout)

        except HomeAssistantError:
            raise
        except Exception as err:
            _LOGGER.error("Error posting readout: %s", err)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="submit_failed",
                translation_placeholders={"error": str(err)}
            ) from err

    # Register the service
    hass.services.async_register(
        DOMAIN,
        SERVICE_SUBMIT_READOUT,
        async_submit_readout,
        schema=SERVICE_SUBMIT_SCHEMA,
    )

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        hass.data[DOMAIN].pop(entry.entry_id)
        # Remove service if no more config entries
        if not hass.data[DOMAIN]:
            hass.services.async_remove(DOMAIN, SERVICE_SUBMIT_READOUT)
    return unload_ok

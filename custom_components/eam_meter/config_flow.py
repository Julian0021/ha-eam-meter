"""Config flow for EAM Meter integration."""
from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigFlow as BaseConfigFlow,
    ConfigFlowResult,
)
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers import selector

from .const import (
    CONF_CONTRACT_ACCOUNT,
    CONF_DELIVERY_POINT,
    CONF_DELIVERY_POINT_NAME,
    CONF_ENTITY_ID,
    DOMAIN,
    MAIN_URL,
)
from .eam_api import (
    DeliveryPoint,
    EamAccountNotFoundError,
    EamAuthError,
    get_delivery_points,
    get_session_key,
    resolve_delivery_point,
)

_LOGGER = logging.getLogger(__name__)

ENTITY_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(
        filter=[
            selector.EntityFilterSelectorConfig(
                domain=["sensor", "number"], device_class="energy"
            ),
            # These have no device class
            selector.EntityFilterSelectorConfig(domain="input_number"),
        ]
    )
)
PASSWORD_SELECTOR = selector.TextSelector(
    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
)


def _title(data: Mapping[str, Any]) -> str:
    """Return the default title of a config entry."""
    return f"EAM Meter ({data[CONF_DELIVERY_POINT_NAME]})"


def _load_delivery_points(username: str, password: str) -> list[DeliveryPoint]:
    """Log in and return the available delivery points."""
    return get_delivery_points(get_session_key(MAIN_URL, username, password), MAIN_URL)


def _resolve(
    username: str, password: str, delivery_point: str
) -> tuple[DeliveryPoint, str | None]:
    """Log in and find the contract account of a delivery point."""
    session_key = get_session_key(MAIN_URL, username, password)
    return resolve_delivery_point(session_key, MAIN_URL, delivery_point)


class ConfigFlow(BaseConfigFlow, domain=DOMAIN):
    """Handle a config flow for EAM Meter."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        self._data: dict[str, Any] = {}
        self._points: list[DeliveryPoint] = []

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the credentials and the entity."""
        errors: dict[str, str] = {}

        if user_input is not None:
            errors = await self._async_login(user_input)
            if not errors:
                return await self.async_step_meter()

        schema = vol.Schema(
            {
                vol.Required(CONF_USERNAME): str,
                vol.Required(CONF_PASSWORD): PASSWORD_SELECTOR,
                vol.Required(CONF_ENTITY_ID): ENTITY_SELECTOR,
            }
        )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(schema, user_input),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the credentials, the entity or the meter."""
        current = self._get_reconfigure_entry().data
        errors: dict[str, str] = {}

        if user_input is not None:
            data = dict(user_input)
            if not data.get(CONF_PASSWORD):
                if data[CONF_USERNAME] != current[CONF_USERNAME]:
                    errors[CONF_PASSWORD] = "password_required"
                data[CONF_PASSWORD] = current[CONF_PASSWORD]
            if not errors:
                errors = await self._async_login(data)
            if not errors:
                return await self.async_step_meter()

        schema = vol.Schema(
            {
                vol.Required(CONF_USERNAME): str,
                vol.Optional(CONF_PASSWORD): PASSWORD_SELECTOR,
                vol.Required(CONF_ENTITY_ID): ENTITY_SELECTOR,
            }
        )
        suggested = user_input or {
            CONF_USERNAME: current[CONF_USERNAME],
            CONF_ENTITY_ID: current.get(CONF_ENTITY_ID),
        }
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle a login that the portal rejected."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the new password."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            _, error = await self._async_call(
                get_session_key,
                MAIN_URL,
                entry.data[CONF_USERNAME],
                user_input[CONF_PASSWORD],
            )
            if error is None:
                return self.async_update_reload_and_abort(
                    entry, data={**entry.data, CONF_PASSWORD: user_input[CONF_PASSWORD]}
                )
            errors["base"] = error

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): PASSWORD_SELECTOR}),
            description_placeholders={"username": entry.data[CONF_USERNAME]},
            errors=errors,
        )

    async def async_step_meter(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose the delivery point. Skipped if there is only one."""
        errors: dict[str, str] = {}
        chosen = user_input[CONF_DELIVERY_POINT] if user_input else None
        if chosen is None and len(self._points) == 1:
            chosen = self._points[0].id

        if chosen is not None:
            result, error = await self._async_call(
                _resolve, self._data[CONF_USERNAME], self._data[CONF_PASSWORD], chosen
            )
            if error is None:
                point, contract_account = result
                return self._async_finish(
                    {
                        **self._data,
                        CONF_DELIVERY_POINT: point.id,
                        CONF_DELIVERY_POINT_NAME: point.label,
                        CONF_CONTRACT_ACCOUNT: contract_account,
                    }
                )
            errors["base"] = error

        default = chosen
        if default is None and self.source == SOURCE_RECONFIGURE:
            default = self._get_reconfigure_entry().data.get(CONF_DELIVERY_POINT)

        schema = vol.Schema(
            {
                vol.Required(CONF_DELIVERY_POINT): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            selector.SelectOptionDict(value=point.id, label=point.label)
                            for point in self._points
                        ]
                    )
                )
            }
        )
        if default in [point.id for point in self._points]:
            schema = self.add_suggested_values_to_schema(
                schema, {CONF_DELIVERY_POINT: default}
            )
        return self.async_show_form(step_id="meter", data_schema=schema, errors=errors)

    async def _async_call(self, func, *args) -> tuple[Any, str | None]:
        """Run a portal function and return its result and an error key."""
        try:
            return await self.hass.async_add_executor_job(func, *args), None
        except EamAuthError:
            return None, "invalid_auth"
        except EamAccountNotFoundError:
            return None, "account_not_found"
        except Exception as err:  # pylint: disable=broad-except
            _LOGGER.error("Error reading the EAM portal: %s", err)
            return None, "cannot_connect"

    async def _async_login(self, data: dict[str, Any]) -> dict[str, str]:
        """Check the credentials and load the delivery points."""
        points, error = await self._async_call(
            _load_delivery_points, data[CONF_USERNAME], data[CONF_PASSWORD]
        )
        if error is not None:
            return {"base": error}
        self._data = data
        self._points = points
        return {}

    def _async_finish(self, data: dict[str, Any]) -> ConfigFlowResult:
        """Create or update the config entry."""
        entry = (
            self._get_reconfigure_entry() if self.source == SOURCE_RECONFIGURE else None
        )
        for other in self._async_current_entries():
            if (
                entry is None or other.entry_id != entry.entry_id
            ) and other.data.get(CONF_DELIVERY_POINT) == data[CONF_DELIVERY_POINT]:
                return self.async_abort(reason="already_configured")

        if entry is None:
            return self.async_create_entry(title=_title(data), data=data)

        # Keep a title that the user has changed
        default_titles = {f"EAM Meter ({entry.data[CONF_USERNAME]})"}
        if CONF_DELIVERY_POINT_NAME in entry.data:
            default_titles.add(_title(entry.data))
        title = _title(data) if entry.title in default_titles else entry.title
        return self.async_update_reload_and_abort(entry, title=title, data=data)

"""Sensor entity for EAM Meter integration."""
from __future__ import annotations

from homeassistant.components.sensor import SensorEntity, SensorDeviceClass, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
)

from .const import DOMAIN


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the EAM Meter sensor entity."""
    async_add_entities([EAMLastReadoutSensor(config_entry.runtime_data, config_entry)])


class EAMLastReadoutSensor(CoordinatorEntity, SensorEntity):
    """Representation of the EAM meter last readout sensor."""

    _attr_has_entity_name = True
    _attr_name = "Last Readout"
    _attr_icon = "mdi:counter"
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_suggested_display_precision = 0

    def __init__(self, coordinator: DataUpdateCoordinator, config_entry: ConfigEntry) -> None:
        """Initialize the sensor entity."""
        super().__init__(coordinator)
        self._config_entry = config_entry
        self._attr_unique_id = f"{config_entry.entry_id}_last_readout"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, config_entry.entry_id)},
            "name": "EAM Meter",
            "manufacturer": "EAM",
            "model": "Meter Readout",
        }

    @property
    def native_value(self) -> int | None:
        """Return the last submitted readout value."""
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.value
    
    @property
    def extra_state_attributes(self) -> dict[str, str] | None:
        """Return additional attributes."""
        if self.coordinator.data is None:
            return None
        return {
            "date": self.coordinator.data.date.strftime("%d.%m.%Y")
        }

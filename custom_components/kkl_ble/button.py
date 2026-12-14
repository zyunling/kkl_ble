"""Button platform for KKL BLE integration."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import logging
from typing import Any

from homeassistant.components.button import (
    ButtonDeviceClass,
    ButtonEntity,
    ButtonEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, SocketClearType
from .coordinator import KKLDataUpdateCoordinator
from .protocol import KKLBLEMeterSocket

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class KKLButtonEntityDescription(ButtonEntityDescription):
    """Class describing KKL button entities."""

    press_action: Callable[[KKLDataUpdateCoordinator], Any] = lambda coord: None


BUTTON_DESCRIPTIONS: tuple[KKLButtonEntityDescription, ...] = (
    KKLButtonEntityDescription(
        key="sync_data",
        translation_key="sync_data",
        device_class=ButtonDeviceClass.UPDATE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        press_action=lambda coord: coord.async_request_refresh(),
    ),
    KKLButtonEntityDescription(
        key="clear_all",
        translation_key="clear_all",
        entity_category=EntityCategory.CONFIG,
        press_action=lambda coord: _async_clear(coord, SocketClearType.ALL),
    ),
)


async def _async_clear(coord: KKLDataUpdateCoordinator, clear_type: SocketClearType) -> None:
    """Send clear zero command and refresh."""
    if isinstance(coord.device, KKLBLEMeterSocket):
        cmd = coord.device.build_clear_zero_command(clear_type)
        # The vendor mini program writes the clear frame and does NOT wait for
        # a response (the socket sends none). Waiting here only causes a
        # timeout and delays the local baseline reset.
        is_eb90 = getattr(coord.device, "is_eb90", False)
        _LOGGER.warning("EB CLEAR press: frame=%s eb90=%s", cmd.hex(), is_eb90)
        resp = await coord.async_send_command(cmd, wait_response=not is_eb90)
        _LOGGER.warning("EB CLEAR sent: resp=%s", resp.hex() if resp else None)
        # EB90 sockets clear counters on the device; reset HA's monotonic
        # baselines too, otherwise the next poll restores the old values.
        if is_eb90:
            coord.reset_runtime_state()
            _LOGGER.warning("EB CLEAR after reset: energy=%s duration=%s",
                            coord.device.data.energy, coord.device.data.duration)
        await coord.async_request_refresh()


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up KKL BLE buttons from a config entry."""
    coordinator: KKLDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]

    if isinstance(coordinator.device, KKLBLEMeterSocket):
        # One-time migration for existing setups: transition sync_data to disabled_by default
        migrated_flag = f"_migrated_sync_data_{entry.entry_id}"
        if not entry.data.get(migrated_flag):
            try:
                from homeassistant.helpers import entity_registry as er
                ent_reg = er.async_get(hass)
                sync_unique_id = f"{coordinator.mac}_sync_data"
                if entity_id := ent_reg.async_get_entity_id("button", DOMAIN, sync_unique_id):
                    reg_entry = ent_reg.async_get(entity_id)
                    if reg_entry and reg_entry.disabled_by is None:
                        ent_reg.async_update_entity(
                            entity_id,
                            disabled_by=er.RegistryEntryDisabler.INTEGRATION,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        )
                hass.config_entries.async_update_entry(
                    entry,
                    data={**entry.data, migrated_flag: True},
                )
            except Exception as err:
                _LOGGER.debug("Could not migrate sync_data button: %s", err)

        # One-time cleanup: older versions exposed three separate clear
        # buttons that no longer exist (EB90 sockets only support clear-all).
        # Removing the code alone leaves orphan entities in the registry, so
        # actively delete those entries once.
        cleanup_flag = f"_removed_legacy_clear_buttons_{entry.entry_id}"
        if not entry.data.get(cleanup_flag):
            try:
                from homeassistant.helpers import entity_registry as er
                ent_reg = er.async_get(hass)
                for suffix in ("clear_energy", "clear_time", "clear_cost"):
                    unique_id = f"{coordinator.mac}_{suffix}"
                    if entity_id := ent_reg.async_get_entity_id("button", DOMAIN, unique_id):
                        ent_reg.async_remove(entity_id)
                        _LOGGER.info("Removed legacy clear button %s", entity_id)
                hass.config_entries.async_update_entry(
                    entry,
                    data={**entry.data, cleanup_flag: True},
                )
            except Exception as err:
                _LOGGER.debug("Could not remove legacy clear buttons: %s", err)

        entities = [
            KKLBLEButtonEntity(coordinator, description)
            for description in BUTTON_DESCRIPTIONS
        ]
        async_add_entities(entities)


class KKLBLEButtonEntity(CoordinatorEntity[KKLDataUpdateCoordinator], ButtonEntity):
    """Representation of a KKL BLE action button."""

    entity_description: KKLButtonEntityDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: KKLDataUpdateCoordinator,
        description: KKLButtonEntityDescription,
    ) -> None:
        """Initialize the button."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.mac}_{description.key}"
        self._attr_device_info = coordinator.device.device_info

    async def async_press(self) -> None:
        """Handle button press."""
        result = self.entity_description.press_action(self.coordinator)
        if result is not None:
            await result

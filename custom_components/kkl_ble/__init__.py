"""The KKL BLE integration."""
from __future__ import annotations

from datetime import timedelta
import logging

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .const import (
    CONF_DEVICE_TYPE,
    CONF_ELECTRIC_PRICE,
    CONF_MAC,
    CONF_PIN,
    CONF_POWER_LIMIT,
    CONF_SCAN_INTERVAL,
    CONF_SN,
    CONF_TOKEN,
    DEFAULT_ELECTRIC_PRICE,
    DEFAULT_POWER_LIMIT,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    KKLDeviceType,
)
from .coordinator import KKLDataUpdateCoordinator
from .protocol import (
    EB90SocketDevice,
    KKLBLEAirController,
    KKLBLEBatteryCharger,
    KKLBLEMeterSocket,
    KKLBLEMultipleSwitch,
    KKLBLEPowerMeter,
    KKLBLESensor,
    KKLDeviceBase,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.SELECT,
]


def create_kkl_device(entry: ConfigEntry) -> KKLDeviceBase:
    """Instantiate appropriate device handler based on configured device type."""
    mac = entry.data[CONF_MAC]
    sn = entry.data.get(CONF_SN, mac.replace(":", ""))
    pin = entry.data.get(CONF_PIN)
    dev_type_str = entry.data.get(CONF_DEVICE_TYPE, KKLDeviceType.SOCKET.value)

    electric_price = entry.options.get(
        CONF_ELECTRIC_PRICE,
        entry.data.get(CONF_ELECTRIC_PRICE, DEFAULT_ELECTRIC_PRICE),
    )
    power_limit = entry.options.get(
        CONF_POWER_LIMIT,
        entry.data.get(CONF_POWER_LIMIT, DEFAULT_POWER_LIMIT),
    )

    if dev_type_str == KKLDeviceType.SOCKET.value:
        return KKLBLEMeterSocket(
            mac=mac,
            sn=sn,
            pin=pin,
            name=entry.title,
            electric_price=electric_price,
            power_limit=power_limit,
        )
    elif dev_type_str == KKLDeviceType.EB_SOCKET.value:
        return EB90SocketDevice(
            mac=mac,
            sn=sn,
            pin=pin,
            name=entry.title,
            electric_price=electric_price,
            power_limit=power_limit,
        )
    elif dev_type_str == KKLDeviceType.MULTIPLE.value:
        return KKLBLEMultipleSwitch(mac=mac, sn=sn, pin=pin, name=entry.title)
    elif dev_type_str == KKLDeviceType.METER.value:
        return KKLBLEPowerMeter(mac=mac, sn=sn, pin=pin, name=entry.title)
    elif dev_type_str == KKLDeviceType.AIR_CONTROLLER.value:
        return KKLBLEAirController(mac=mac, sn=sn, pin=pin, name=entry.title)
    elif dev_type_str == KKLDeviceType.BATTERY_CHARGER.value:
        return KKLBLEBatteryCharger(mac=mac, sn=sn, pin=pin, name=entry.title)
    elif dev_type_str == KKLDeviceType.SENSOR.value:
        return KKLBLESensor(mac=mac, sn=sn, pin=pin, name=entry.title)

    return KKLBLEMeterSocket(
        mac=mac,
        sn=sn,
        pin=pin,
        name=entry.title,
        electric_price=electric_price,
        power_limit=power_limit,
    )


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up KKL BLE from a config entry."""
    hass.data.setdefault(DOMAIN, {})

    device = create_kkl_device(entry)
    scan_interval = entry.options.get(
        CONF_SCAN_INTERVAL,
        entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
    )
    token = entry.options.get(
        CONF_TOKEN,
        entry.data.get(CONF_TOKEN),
    )

    coordinator = KKLDataUpdateCoordinator(
        hass,
        device=device,
        token=token,
        scan_interval_sec=scan_interval,
        config_entry=entry,
    )

    # Register Bluetooth advertisement callback
    entry.async_on_unload(
        bluetooth.async_register_callback(
            hass,
            coordinator.handle_bluetooth_advertisement,
            bluetooth.BluetoothCallbackMatcher(address=device.mac),
            bluetooth.BluetoothScanningMode.ACTIVE,
        )
    )

    # Fetch initial state
    try:
        await coordinator.async_config_entry_first_refresh()
    except Exception as err:
        _LOGGER.warning(
            "Initial refresh failed for %s (%s). Will retry in background: %s",
            device.mac,
            device.name,
            err,
        )

    hass.data[DOMAIN][entry.entry_id] = coordinator

    # Forward setup to all entity platforms
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Listen for options updates
    entry.async_on_unload(entry.add_update_listener(async_update_options))

    return True


async def async_update_options(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Handle options update."""
    coordinator: KKLDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    scan_interval = entry.options.get(
        CONF_SCAN_INTERVAL,
        entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
    )
    coordinator.update_interval = timedelta(seconds=scan_interval)

    new_token = entry.options.get(CONF_TOKEN)
    if new_token is not None:
        coordinator.set_token(new_token)

    new_sn = entry.options.get(CONF_SN)
    if new_sn:
        coordinator.device.sn = new_sn.strip()

    new_pin = entry.options.get(CONF_PIN)
    if new_pin is not None:
        coordinator.device.pin = new_pin.strip()

    if isinstance(coordinator.device, KKLBLEMeterSocket):
        new_price = entry.options.get(CONF_ELECTRIC_PRICE)
        if new_price is not None:
            coordinator.device.electric_price = new_price
            coordinator.device.data.unit_price = new_price

        new_power_limit = entry.options.get(CONF_POWER_LIMIT)
        if new_power_limit is not None:
            coordinator.device.power_limit = new_power_limit
            coordinator.device.data.power_limit = new_power_limit

    await coordinator.async_request_refresh()


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a KKL BLE config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        coordinator: KKLDataUpdateCoordinator = hass.data[DOMAIN].pop(entry.entry_id)
        await coordinator.async_disconnect()
        try:
            from bleak_retry_connector import close_stale_connections_by_address
            await close_stale_connections_by_address(coordinator.mac)
        except Exception:
            pass

    return unload_ok

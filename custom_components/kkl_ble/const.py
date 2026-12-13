"""Constants for the KKL BLE integration."""
from __future__ import annotations

try:
    from enum import StrEnum
except ImportError:
    from enum import Enum

    class StrEnum(str, Enum):  # type: ignore[no-redef]
        """Fallback for StrEnum on Python < 3.11."""
        pass

from typing import Final

DOMAIN: Final = "kkl_ble"
NAME: Final = "KKL BLE"

# GATT Service and Characteristic UUIDs (Microchip / ISSC transparent UART)
ISSC_SERVICE_UUID: Final = "49535343-fe7d-4ae5-8fa9-9fafd205e455"
ISSC_CHAR_RX_UUID: Final = "49535343-1e4d-4bd9-ba61-23c647249616"  # Notify / Listen
ISSC_CHAR_TX_UUID: Final = "49535343-8841-43f4-a8d4-ecbe34729bb3"  # Write without response

# Device name prefix in BLE advertising
DEFAULT_NAME_PREFIX: Final = "YUNM"

# Configuration and options keys
CONF_MAC: Final = "mac"
CONF_SN: Final = "sn"
CONF_PIN: Final = "pin"
CONF_TOKEN: Final = "token"
CONF_DEVICE_TYPE: Final = "device_type"
CONF_SCAN_INTERVAL: Final = "scan_interval"
CONF_ELECTRIC_PRICE: Final = "electric_price"
CONF_POWER_LIMIT: Final = "power_limit"
CONF_USE_CLOUD_FALLBACK: Final = "use_cloud_fallback"

# Default configuration values
DEFAULT_SCAN_INTERVAL: Final = 30  # seconds
DEFAULT_ELECTRIC_PRICE: Final = 0.6  # currency unit per kWh
DEFAULT_POWER_LIMIT: Final = 2500  # Watts

# Grid carbon emission factor (kg CO2 per kWh).
# Source: China MEE / NBS, 2023 national average grid emission factor 0.5306
# kgCO2/kWh. Change here to use a regional factor (e.g. East China 0.5500).
CO2_EMISSION_FACTOR: Final = 0.5306
DEFAULT_TIMEOUT: Final = 10.0  # seconds

# Frame Protocol Headers
FRAME_HEADER_MODE1: Final = bytes([0xEC, 0xED])  # 236, 237
FRAME_HEADER_MODE2: Final = bytes([0xCE, 0xDE])  # 206, 222
FRAME_HEADER_MODE3: Final = bytes([0xCE, 0xDE])  # 206, 222
FRAME_HEADER_DEFAULT: Final = bytes([0x93, 0x92])  # 147, 146
FRAME_HEADER_OPEN: Final = bytes([0xF0, 0x0F])  # 240, 15

# Supported Device Types
class KKLDeviceType(StrEnum):
    """Supported KKL device types."""
    SOCKET = "socket"  # BLE Metering Socket (classic 0xECED / 0xCAC4 protocol)
    EB_SOCKET = "eb_socket"  # BLE Metering Socket (0xEB90 protocol variant, FF00 GATT)
    MULTIPLE = "multiple"  # Multi-gang switch (Future extension)
    METER = "meter"  # Electricity Meter (Future extension)
    AIR_CONTROLLER = "air_controller"  # AC IR Controller (Future extension)
    BATTERY_CHARGER = "battery_charger"  # Battery Charger (Future extension)
    SENSOR = "sensor"  # Environmental / water sensor (Future extension)

# Socket Clear Types
class SocketClearType(StrEnum):
    """Socket statistic clear type."""
    ALL = "all"
    ENERGY = "energy"
    TIME = "time"
    COST = "cost"

# Power on default behavior
class PowerOnState(StrEnum):
    """Power-on state after outage."""
    OFF = "off"
    ON = "on"
    RESTORE = "restore"

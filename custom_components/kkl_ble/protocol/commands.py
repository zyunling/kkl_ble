"""Command builders and response decoders for KKL BLE metering socket and devices."""
from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Any

from ..const import CO2_EMISSION_FACTOR, PowerOnState, SocketClearType
from .crc import parse_mac_from_local_name
from .framing import create_long_frame, encrypt_payload_v2

_LOGGER = logging.getLogger(__name__)

# Command Opcode Identifiers (based on KKL UART protocol specification)
CMD_GET_STATUS: int = 0x01  # Query real-time electrical data
CMD_SET_ONOFF: int = 0x02  # Relay ON / OFF
CMD_CLEAR_ZERO: int = 0x03  # Clear statistics (energy, time, cost, all)
CMD_SET_CFG_METER: int = 0x04  # Set price and power threshold
CMD_SET_POWER_LIMIT: int = 0x05  # Set overload protection limit
CMD_SET_POWER_ON_STATUS: int = 0x06  # Set power-on default state
CMD_SET_INCHING: int = 0x07  # Set inching timer


def _wrap_payload(mac: str, payload: bytes | bytearray, mode: int) -> bytes:
    """Wrap payload with Mode 2 AES encryption if mode is 2, else return raw payload bytes."""
    p = bytes(payload)
    if mode == 2:
        return encrypt_payload_v2(mac, p)
    return p


@dataclass
class SocketData:
    """Parsed real-time and cumulative socket measurement data."""

    is_on: bool = False
    voltage: float = 0.0  # V
    current: float = 0.0  # A
    power: float = 0.0  # W
    power_factor: float = 1.0  # 0.0 - 1.0
    energy: float = 0.0  # kWh
    cost: float = 0.0  # Currency units
    duration: int = 0  # Seconds
    co2_emission: float = 0.0  # kg CO2
    power_limit: int = 2500  # W
    valid_power: int = 15  # W (minimum active power threshold to accumulate time/energy)
    unit_price: float = 0.6  # Currency / kWh
    inching_switch: bool = False
    inching_time: int = 0  # Seconds
    power_on_status: PowerOnState = PowerOnState.RESTORE


def build_get_socket_data_cmd(mac: str, mode: int = 1) -> bytes:
    """Build BLE frame to query real-time electrical data (sync_socket_data).

    Uses the exact 3-byte payload [0xd3, 0xdb, 0xd3] recognized by KKL socket firmware.
    """
    payload = bytes([0xd3, 0xdb, 0xd3])
    return create_long_frame(mac, _wrap_payload(mac, payload, mode), mode=mode)


def build_get_socket_data_cmd_v5(mac: str, mode: int = 1) -> bytes:
    """Build BLE frame to query real-time electrical data for YM-S1-BES V5 (E429).

    Uses the exact 3-byte payload [0xab, 0xa3, 0xab] recognized by V5 socket firmware.
    """
    payload = bytes([0xab, 0xa3, 0xab])
    return create_long_frame(mac, _wrap_payload(mac, payload, mode), mode=mode)


def build_set_onoff_cmd(mac: str, is_on: bool, mode: int = 1) -> bytes:
    """Build BLE frame to switch relay ON or OFF (set_dev_onoff)."""
    payload = bytes([CMD_SET_ONOFF, 0x01 if is_on else 0x00])
    return create_long_frame(mac, _wrap_payload(mac, payload, mode), mode=mode)


def build_clear_zero_cmd(mac: str, clear_type: SocketClearType, mode: int = 1) -> bytes:
    """Build BLE frame to reset meter stats (clear_zero).

    Types:
        ENERGY -> 1
        TIME   -> 2
        COST   -> 3
        ALL    -> 0
    """
    code_map = {
        SocketClearType.ENERGY: 0x01,
        SocketClearType.TIME: 0x02,
        SocketClearType.COST: 0x03,
        SocketClearType.ALL: 0x00,
    }
    cmd_code = code_map.get(clear_type, 0x00)
    payload = bytes([CMD_CLEAR_ZERO, cmd_code])
    return create_long_frame(mac, _wrap_payload(mac, payload, mode), mode=mode)


def build_set_cfg_meter_cmd(
    mac: str,
    unit_price: float,
    power_threshold: int = 0,
    mode: int = 1,
) -> bytes:
    """Build BLE frame to configure unit price and power threshold (set_cfg_meter).

    unit_price: in cents (e.g. 0.60 * 100 = 60).
    power_threshold: in Watts (2 bytes big endian).
    """
    price_cents = int(round(unit_price * 100)) & 0xFFFF
    payload = bytearray([CMD_SET_CFG_METER])
    payload.append((price_cents >> 8) & 0xFF)
    payload.append(price_cents & 0xFF)
    payload.append((power_threshold >> 8) & 0xFF)
    payload.append(power_threshold & 0xFF)
    return create_long_frame(mac, _wrap_payload(mac, bytes(payload), mode), mode=mode)


def build_set_power_limit_cmd(
    mac: str,
    upper_limit: int = 2500,
    lower_limit: int = 0,
    mode: int = 1,
) -> bytes:
    """Build BLE frame to set power alarm/overload limits (set_power_limit)."""
    payload = bytearray([CMD_SET_POWER_LIMIT])
    payload.append((upper_limit >> 8) & 0xFF)
    payload.append(upper_limit & 0xFF)
    payload.append((lower_limit >> 8) & 0xFF)
    payload.append(lower_limit & 0xFF)
    return create_long_frame(mac, _wrap_payload(mac, bytes(payload), mode), mode=mode)


def build_set_power_on_status_cmd(
    mac: str,
    status: PowerOnState,
    mode: int = 1,
) -> bytes:
    """Build BLE frame to configure default power-on behavior (set_power_on_status).

    0: Off, 1: On, 2: Restore
    """
    status_map = {
        PowerOnState.OFF: 0x00,
        PowerOnState.ON: 0x01,
        PowerOnState.RESTORE: 0x02,
    }
    payload = bytes([CMD_SET_POWER_ON_STATUS, status_map.get(status, 0x02)])
    return create_long_frame(mac, _wrap_payload(mac, payload, mode), mode=mode)


def build_set_inching_cmd(
    mac: str,
    enable: bool,
    duration_seconds: int,
    mode: int = 1,
) -> bytes:
    """Build BLE frame to configure inching switch (set_dev_inching)."""
    payload = bytearray([CMD_SET_INCHING, 0x01 if enable else 0x00])
    payload.append((duration_seconds >> 8) & 0xFF)
    payload.append(duration_seconds & 0xFF)
    return create_long_frame(mac, _wrap_payload(mac, bytes(payload), mode), mode=mode)


def parse_socket_data_payload(
    payload: bytes | bytearray,
    default_price: float = 0.6,
) -> SocketData:
    """Parse raw BLE response payload into SocketData for KKL metering socket (YM-S1-BES V4)."""
    data = SocketData(unit_price=default_price)
    if not payload:
        return data

    try:
        length = len(payload)

        # 1. KKL V4/V5 32-byte response format (masked with socket XOR key in payload[2])
        if length >= 28:
            mask = payload[2]
            unmasked = bytes([b ^ mask for b in payload])

            # [6] or [1]: Relay state (0x01 = ON, 0x1D = ON)
            data.is_on = bool(unmasked[6] == 1 or unmasked[1] in (0x1D, 0x01))

            # [7..10]: Cumulative Duration (use_time, 4 bytes big-endian, in minutes)
            raw_time_mins = (unmasked[7] << 24) | (unmasked[8] << 16) | (unmasked[9] << 8) | unmasked[10]
            data.duration = raw_time_mins * 60

            # [11..12]: Active Power (power, 2 bytes big-endian, in 0.1 W)
            raw_p = (unmasked[11] << 8) | unmasked[12]
            data.power = round(raw_p / 10.0, 1)

            # [13..14]: Voltage (voltage, 2 bytes big-endian, in 0.1 V)
            raw_v = (unmasked[13] << 8) | unmasked[14]
            data.voltage = round(raw_v / 10.0, 1)

            # [15..16]: Current (current, 2 bytes big-endian, in mA)
            raw_i = (unmasked[15] << 8) | unmasked[16]
            data.current = round(raw_i / 1000.0, 3)

            # [17]: Power Factor (power_factor, 1 byte, in 0.01 / percentage)
            data.power_factor = round(unmasked[17] / 100.0, 2)

            # [18..19]: Overload Power Limit (W)
            if length > 19:
                data.power_limit = (unmasked[18] << 8) | unmasked[19]

            # [20..23]: Unit Price (in cents / 0.01)
            if length > 23:
                raw_price = (unmasked[20] << 24) | (unmasked[21] << 16) | (unmasked[22] << 8) | unmasked[23]
                if raw_price > 0:
                    data.unit_price = round(raw_price / 100.0, 2)

            # Cumulative Energy (use_value, in 0.01 kWh at [3..6], or 0.001 kWh at [24..27])
            raw_e3 = (unmasked[3] << 24) | (unmasked[4] << 16) | (unmasked[5] << 8) | unmasked[6]
            raw_e24 = (
                (unmasked[24] << 24) | (unmasked[25] << 16) | (unmasked[26] << 8) | unmasked[27]
                if length >= 28
                else 0
            )
            if raw_e3 > 0:
                data.energy = round(raw_e3 / 100.0, 3)
            elif raw_e24 > 0:
                data.energy = round(raw_e24 / 1000.0, 3)
            else:
                data.energy = 0.0

            data.cost = round(data.energy * data.unit_price, 2)
            data.co2_emission = round(data.energy * CO2_EMISSION_FACTOR, 3)
            return data

        # 2. KKL V5 18-byte response format (masked with socket XOR key in payload[2])
        if 16 <= length <= 20:
            mask = payload[2]
            unmasked = bytes([b ^ mask for b in payload])

            # [0]: Relay state (0x01 = ON, 0x00 = OFF)
            data.is_on = bool(unmasked[0] == 1)

            # [10..11]: Active Power (in 0.1 W, e.g. 35 -> 3.5 W)
            raw_p = (unmasked[10] << 8) | unmasked[11]
            data.power = round(raw_p / 10.0, 1)

            # [12..13]: Voltage (in 0.1 V, e.g. 2314 -> 231.4 V)
            raw_v = (unmasked[12] << 8) | unmasked[13]
            data.voltage = round(raw_v / 10.0, 1)

            # [14..15]: Current (in 0.001 A, e.g. 76 -> 0.076 A)
            raw_i = (unmasked[14] << 8) | unmasked[15]
            data.current = round(raw_i / 1000.0, 3)

            # [16]: Power Factor (in 0.01, e.g. 18 -> 0.18)
            data.power_factor = round(unmasked[16] / 100.0, 2)

            # [2..9]: Cumulative Energy (in 0.001 kWh)
            raw_e = int.from_bytes(unmasked[2:10], "big")
            data.energy = round(raw_e / 1000.0, 3)

            data.cost = round(data.energy * default_price, 2)
            data.co2_emission = round(data.energy * CO2_EMISSION_FACTOR, 3)
            return data

        # 3. Guarded unmasked packet format (payload[0] == 0x01 and payload[1] in (0x00, 0x01))
        if length >= 14 and payload[0] == 0x01 and payload[1] in (0x00, 0x01):
            data.is_on = bool(payload[1] == 1)
            raw_v = (payload[2] << 8) | payload[3]
            data.voltage = round(raw_v / 10.0, 1)
            raw_i = (payload[4] << 8) | payload[5]
            data.current = round(raw_i / 1000.0, 3)
            raw_p = (payload[6] << 8) | payload[7]
            data.power = round(raw_p / 10.0, 1)
            if length >= 10:
                raw_pf = (payload[8] << 8) | payload[9]
                data.power_factor = round(min(raw_pf / 100.0, 1.0), 2)
            if length >= 14:
                raw_e = (payload[10] << 24) | (payload[11] << 16) | (payload[12] << 8) | payload[13]
                data.energy = round(raw_e / 1000.0, 3)
                data.co2_emission = round(data.energy * CO2_EMISSION_FACTOR, 3)
            if length >= 18:
                data.duration = (payload[14] << 24) | (payload[15] << 16) | (payload[16] << 8) | payload[17]
            if length >= 22:
                raw_cost = (payload[18] << 24) | (payload[19] << 16) | (payload[20] << 8) | payload[21]
                data.cost = round(raw_cost / 100.0, 2)
            else:
                data.cost = round(data.energy * default_price, 2)
            return data

        # 4. For any other lengths, do not attempt to parse raw masked bytes as numbers
        _LOGGER.debug("Unhandled payload length (%d bytes): %s", length, payload.hex())

    except Exception as err:
        _LOGGER.warning("Error parsing socket telemetry payload (%s): %s", bytes(payload).hex(), err)

    return data

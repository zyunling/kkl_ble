"""EB90 protocol implementation for KKL / Yunmu sockets that use the 0xEB90 frame header.

This protocol was reverse engineered from the vendor WeChat mini program
(AppID wx92a8e4fd4e84a391). It is a completely different wire format from the
classic 0xECED / 0xCAC4 KKL protocol, using FF00/FF01/FF02 GATT UUIDs.

Frame layout (all multi-byte integers are BIG-ENDIAN, JS DataView default):
    [0xEB90 header u16][command u16][length u16 = total word count][data ...][checksum u16]
    checksum = ~(sum of all preceding u16 words) & 0xFFFF
"""
from __future__ import annotations

import logging
import struct
from typing import Any

from ..const import CO2_EMISSION_FACTOR, PowerOnState, SocketClearType
from .commands import SocketData

_LOGGER = logging.getLogger(__name__)

EB90_HEADER = 0xEB90  # decimal 60304 as used by the mini program

# GATT endpoints specific to the EB90 sockets
EB90_SERVICE_UUID = "0000ff00-0000-1000-8000-00805f9b34fb"
EB90_NOTIFY_UUID = "0000ff01-0000-1000-8000-00805f9b34fb"
EB90_WRITE_UUID = "0000ff02-0000-1000-8000-00805f9b34fb"

# Commands
CMD_REALTIME = 0xF001       # request live telemetry
CMD_PARAMS = 0xF002         # read/write configuration
CMD_FLASH = 0xF004          # read flash / firmware version
CMD_SWITCH = 0xF008         # relay control + countdown
CMD_RECORD_MIN = 0xF00D     # 60-minute history
CMD_RECORD_HOUR = 0xF00E    # 48-hour history
CMD_RECORD_DAY = 0xF00F     # 90-day history
CMD_CLEAR = 0xF020          # clear accumulated data
CLEAR_ALL_VALUE = 0x4352    # vendor mini program fixed clear-all value (17234)


def _checksum(words: list[int]) -> int:
    """~(sum of all u16 words) truncated to 16 bits (JS setInt16 semantics)."""
    return (~(sum(words) & 0xFFFFFFFF)) & 0xFFFF


def build_query(command: int) -> bytes:
    """Build the 8-byte no-data query frame: [EB90][cmd][4][checksum]."""
    words = [EB90_HEADER, command, 4]
    return struct.pack(">HHHH", EB90_HEADER, command, 4, _checksum(words))


def build_clear(value: int = CLEAR_ALL_VALUE) -> bytes:
    """Build the 10-byte clear-data frame (mini program clearData command).

    Layout: [EB90][0xF020][5 words][value][checksum]. The vendor mini program
    sends a single fixed value 0x4352 to clear all accumulated counters; there
    is no per-counter clear in this protocol variant.
    """
    words = [EB90_HEADER, CMD_CLEAR, 5, value]
    return struct.pack(">HHHHH", *words, _checksum(words))


def build_switch(on: bool, countdown: int = 0) -> bytes:
    """Build the 14-byte relay control frame.

    NOTE: protocol is inverted - ON is written as 0, OFF as 1
    (matches mini program: switch_state ? 0 : 1).
    """
    state = 0 if on else 1
    cd_hi = int(countdown / 65536)
    cd_lo = countdown % 65536
    command, length = CMD_SWITCH, 7
    words = [EB90_HEADER, command, length, state, cd_hi, cd_lo]
    return struct.pack(
        ">HHHHHHH",
        EB90_HEADER, command, length,
        state, cd_hi, cd_lo, _checksum(words),
    )


def build_set_config(
    overpressure: int = 0,
    undervoltage: int = 0,
    overcurrent: int = 0,
    overload_power: int = 0,
    low_power: int = 0,
    unit_price: float = 0.6,
    password: int = 0,
    options: int = 0,
    device_name_ascii: str = "",
    model_code: str = "B0",
) -> bytes:
    """Build the 56-byte 0xF002 configuration frame (matches mini program buildData).

    Word layout after the 6-byte header:
        6: overpressure, 8: undervoltage, 10: overcurrent,
        12: overload_power, 14: low_power, 16: price(*100),
        18: password, 20: options, 22..47: device name ascii (13 words),
        48..52: reserved zeros, 54: checksum
    """
    length = 28
    # Mini program pads device name to 48 chars with "40" (ASCII '@') repeated.
    name = (device_name_ascii or "")[:48]
    name = name + "@@" * ((48 - len(name)) // 2)
    suffix = "B1" if model_code == "EM12" else "B0"
    blob = name + suffix
    name_words: list[int] = []
    for i in range(13):
        chunk = blob[i * 4:(i + 1) * 4].ljust(4, "0")
        try:
            name_words.append(int(chunk, 16))
        except ValueError:
            name_words.append(0)

    price_cents = int(round(unit_price * 100))
    body = [
        overpressure, undervoltage, overcurrent, overload_power, low_power,
        price_cents, int(password), int(options),
    ] + name_words + [0, 0, 0]
    words = [EB90_HEADER, CMD_PARAMS, length] + body
    if len(words) != 27:
        _LOGGER.debug("EB90 config word count unexpected: %d", len(words))
    chk = _checksum(words)
    return struct.pack(">28H", *(words + [chk]))


def parse_header(data: bytes) -> tuple[int, int, int]:
    """Return (header, command, word_count) from a response frame."""
    if len(data) < 6:
        return (0, 0, 0)
    return struct.unpack_from(">HHH", data, 0)


def is_eb90_frame(data: bytes) -> bool:
    """Check whether a raw byte buffer starts with a valid EB90 frame."""
    header, cmd, words = parse_header(data)
    return header == EB90_HEADER and 0 <= words <= 512


def parse_realtime(data: bytes) -> SocketData | None:
    """Parse an 0xF001 realtime response into SocketData.

    Field offsets match the mini program parseOnlineData (payload starts at 6).
    """
    result = SocketData()
    if len(data) < 30:
        _LOGGER.debug("EB90 realtime frame too short: %d", len(data))
        return None
    o = 6
    result.voltage = round(0.001 * _i32(data, o), 1); o += 4
    result.current = round(0.001 * _i32(data, o), 3); o += 4
    result.power = round(0.001 * _i32(data, o), 1); o += 4
    result.frequency = round(0.1 * _i16(data, o), 1); o += 2
    pf = 0.01 * _i16(data, o); o += 2
    energy_raw = 0.001 * _i32(data, o); o += 4
    result.duration = _i32(data, o); o += 4  # seconds, per mini program

    # Power factor sign / capacitive-inductive handling
    if round(pf, 2) in (0.0, 1.0):
        result.power_factor = round(abs(pf), 2)
    else:
        result.power_factor = round(abs(pf), 2)

    result.energy = round(energy_raw, 3)
    result.cost = round(result.energy * result.unit_price, 2)
    result.co2_emission = round(result.energy * CO2_EMISSION_FACTOR, 3)
    # Diagnostic: expose the raw on-time counter so a wrong unit can be
    # identified from the log without another firmware round-trip.
    _LOGGER.debug(
        "EB90 realtime parsed: V=%.1f I=%.3f P=%.1f energy=%.3f duration_raw=%d",
        result.voltage, result.current, result.power, result.energy, result.duration,
    )
    return result


def parse_switch(data: bytes) -> bool | None:
    """Parse an 0xF008 response -> True when relay is ON (state word 0)."""
    if len(data) < 8:
        return None
    return _i16(data, 6) == 0


def _i16(data: bytes, o: int) -> int:
    return struct.unpack_from(">h", data, o)[0]


def _i32(data: bytes, o: int) -> int:
    return struct.unpack_from(">i", data, o)[0]

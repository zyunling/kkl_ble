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


# Default config values from the vendor mini program. Used only as a
# last-resort fallback when the socket does not answer a config read.
DEFAULT_CONFIG: dict[str, Any] = {
    "overpressure": 2800,      # 280.0 V, stored as x10
    "undervoltage": 1700,      # 170.0 V, stored as x10
    "overcurrent": 160,        # 16.0 A, stored as x10
    "overload_power": 2000,    # 2000 W
    "low_power": 50,           # W
    "price_cents": 57,         # 0.57 yuan, stored as x100
    "password": 0,
    # Safe fallback: relay_status=0 (restore), all feature flags off,
    # backlight_level=0. Only used when a config read fails; a real read
    # (cached in EB90SocketDevice._config) is always preferred for writes.
    "options": 0x0000,
    "name_words": [0x4040] * 13,  # '@' padding
}


def parse_config(data: bytes) -> dict[str, Any] | None:
    """Parse a 56-byte (28-word) 0xF002 configuration frame into raw words.

    Word indices (header/cmd/len occupy 0..2):
        3 overpressure(x10), 4 undervoltage(x10), 5 overcurrent(x10),
        6 overload_power(W), 7 low_power(W), 8 price(x100), 9 password,
        10 options(bitfield), 11..23 device-name words (13), 24..26 reserved,
        27 checksum.
    Values are kept in their raw on-wire units so a read-modify-write does not
    lose precision or clobber unrelated settings.
    """
    if len(data) < 56:
        return None
    header, cmd, _ = parse_header(data)
    if header != EB90_HEADER or cmd != CMD_PARAMS:
        return None
    words = struct.unpack_from(">28H", data, 0)
    return {
        "overpressure": words[3],
        "undervoltage": words[4],
        "overcurrent": words[5],
        "overload_power": words[6],
        "low_power": words[7],
        "price_cents": words[8],
        "password": words[9],
        "options": words[10],
        "name_words": list(words[11:24]),
    }


def build_set_config(cfg: dict[str, Any], **changes: Any) -> bytes:
    """Build the 56-byte 0xF002 config frame from a full config dict.

    ``cfg`` must be a dict returned by :func:`parse_config` (or DEFAULT_CONFIG).
    Only keys present in ``changes`` are overridden, so unrelated settings such
    as over/under-voltage and the device name are preserved on write-back.
    """
    merged = dict(cfg)
    merged.update(changes)
    name_words = list(merged.get("name_words") or DEFAULT_CONFIG["name_words"])
    name_words = (name_words + [0x4040] * 13)[:13]
    body = [
        int(merged.get("overpressure", 0)),
        int(merged.get("undervoltage", 0)),
        int(merged.get("overcurrent", 0)),
        int(merged.get("overload_power", 0)),
        int(merged.get("low_power", 0)),
        int(merged.get("price_cents", 0)),
        int(merged.get("password", 0)),
        int(merged.get("options", 0)),
    ] + name_words + [0, 0, 0]
    words = [EB90_HEADER, CMD_PARAMS, 28] + body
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

"""EB90-protocol metering socket device handler.

This device speaks the 0xEB90 wire format (FF00/FF01/FF02 GATT) used by a
different hardware revision of the KKL / Yunmu smart metering sockets. It
exposes the same SocketData model and command API as KKLBLEMeterSocket, so all
existing sensor / switch / button / number / select platforms work unchanged.
"""
from __future__ import annotations

import logging
from typing import Any

from ...const import (
    CO2_EMISSION_FACTOR,
    DEFAULT_ELECTRIC_PRICE,
    DEFAULT_POWER_LIMIT,
    KKLDeviceType,
    PowerOnState,
    SocketClearType,
)
from .. import eb90
from ..commands import SocketData
from .socket import KKLBLEMeterSocket

_LOGGER = logging.getLogger(__name__)


class EB90SocketDevice(KKLBLEMeterSocket):
    """KKL/Yunmu metering socket using the 0xEB90 protocol variant.

    Inherits KKLBLEMeterSocket so every HA platform (sensor/switch/button/
    number/select) that checks ``isinstance(device, KKLBLEMeterSocket)`` keeps
    working. Only the wire protocol and GATT endpoints differ.
    """

    def __init__(
        self,
        mac: str,
        sn: str,
        pin: str | None = None,
        name: str | None = None,
        electric_price: float = DEFAULT_ELECTRIC_PRICE,
        power_limit: int = DEFAULT_POWER_LIMIT,
        mode: int = 1,
    ) -> None:
        # Delegate to KKLBLEMeterSocket so the shared SocketData model and
        # platform isinstance() checks are preserved.
        super().__init__(
            mac=mac,
            sn=sn,
            pin=pin,
            name=name,
            electric_price=electric_price,
            power_limit=power_limit,
            mode=mode,
        )
        self.device_type = KKLDeviceType.EB_SOCKET
        self.model = "YM-EB90"
        self.firmware_version = "unknown"
        self._active_poll_cmd: bytes = eb90.build_query(eb90.CMD_REALTIME)
        self._initialized = False
        # Distinguish real cumulative on-time from an offset seen at first boot.
        self._duration_offset: int | None = None
        # Last config read from the socket (0xF002). Used as the base for
        # read-modify-write so changing one setting does not clobber others.
        self._config: dict[str, Any] | None = None

    # ---- protocol identity (used by coordinator to pick GATT UUIDs) ----
    @property
    def is_eb90(self) -> bool:
        return True

    def handle_notification_chunk(self, chunk: bytes) -> bytes | None:
        """Reassemble EB90 frames. The classic FrameReassembler targets a
        different header, so handle EB90 wire format here.

        Length field = total number of u16 words in the frame.
        Notifications normally arrive as one complete frame, but we buffer
        across chunks and resync on the 0xEB90 header for robustness.
        """
        self._notify_buf = getattr(self, "_notify_buf", bytearray()) + bytearray(chunk)
        buf = self._notify_buf
        while len(buf) >= 6:
            header, cmd, words = eb90.parse_header(bytes(buf))
            if header != eb90.EB90_HEADER or words < 4 or words > 256:
                del buf[0]  # resync one byte at a time
                continue
            total = words * 2
            if len(buf) < total:
                break  # wait for remaining chunks
            frame = bytes(buf[:total])
            del buf[:total]
            self.parse_payload(frame)
            self.notify_callbacks()
            return frame
        return None

    @property
    def gatt_uuids(self) -> tuple[str, str, str]:
        """Return (service, notify/rx, write/tx) UUIDs."""
        return (
            eb90.EB90_SERVICE_UUID,
            eb90.EB90_NOTIFY_UUID,
            eb90.EB90_WRITE_UUID,
        )

    def parse_payload(self, payload: bytes) -> None:
        """Parse a complete reassembled EB90 frame."""
        header, command, words = eb90.parse_header(payload)
        if header != eb90.EB90_HEADER:
            _LOGGER.debug("Not an EB90 frame: %s", payload.hex())
            return

        if command == eb90.CMD_REALTIME:
            rt = eb90.parse_realtime(payload)
            if rt is None:
                return
            # Realtime frame (0xF001) does not carry relay state. Preserve the
            # current is_on, which is maintained separately by 0xF008 replies
            # and by optimistic updates on turn_on/turn_off. Otherwise replacing
            # self.data with a fresh SocketData would reset is_on to False and
            # the switch would flip back to OFF on every poll.
            rt.is_on = self.data.is_on
            rt.unit_price = self.electric_price
            rt.power_limit = self.power_limit
            rt.cost = round(rt.energy * self.electric_price, 2)
            # Preserve cumulative energy across a device-side reset (drops to 0).
            if rt.energy < self.data.energy and rt.energy == 0.0:
                rt.energy = self.data.energy
                rt.cost = round(rt.energy * self.electric_price, 2)
                rt.co2_emission = round(rt.energy * CO2_EMISSION_FACTOR, 3)

            # On-time counter: the device reports elapsed seconds since its own
            # last clear (verified 1:1 against wall clock). It can jump back to 0
            # after a device reboot/clear, so keep it monotonic by never going
            # backwards. Persist the last value so an HA restart does not reset it.
            prev_duration = getattr(self, "_persisted_duration", 0) or 0
            if rt.duration < prev_duration:
                _LOGGER.debug(
                    "EB90 on-time counter reset (%d -> %d); retaining previous value",
                    prev_duration, rt.duration,
                )
                rt.duration = prev_duration
            self._persisted_duration = rt.duration
            self.data = rt
        elif command == eb90.CMD_SWITCH:
            state = eb90.parse_switch(payload)
            if state is not None:
                self.data.is_on = state
        elif command == eb90.CMD_PARAMS:
            cfg = eb90.parse_config(payload)
            if cfg is not None:
                self._config = cfg
                # Keep displayed price/limit in sync with what the socket holds.
                self.electric_price = round(cfg["price_cents"] / 100, 2)
                self.data.unit_price = self.electric_price
                self.power_limit = cfg["overload_power"]
                self.data.power_limit = self.power_limit
                _LOGGER.debug("EB90 config cached: price=%s limit=%s",
                              self.electric_price, self.power_limit)
                # One-shot diagnostic: decode the full options bitfield so the
                # power-on relay state can be verified after the safety fix.
                if not getattr(self, "_options_logged", False):
                    bits = format(cfg["options"] & 0x1FFF, "013b")
                    relay_status = int(bits[1:3], 2)  # 0=restore,1=off,2=on
                    _LOGGER.warning(
                        "EB90 CONFIG options=0x%04X bits=%s relay_status=%s "
                        "(0=restore/keep, 1=power-on-OFF, 2=power-on-ON) "
                        "low_power=%s overload_power=%s",
                        cfg["options"], bits, relay_status,
                        cfg["low_power"], cfg["overload_power"],
                    )
                    self._options_logged = True

        self.available = True
        # Keep the sensor STATE constant. Including the per-frame command word
        # made it flip between 0xF008/0xF001 on every poll, flooding the HA
        # logbook. Protocol identity is static; the last command is diagnostic
        # metadata and belongs in attributes (attribute changes do not create
        # logbook entries, only state changes do).
        self.protocol_mode = "EB90 (0xEB90)"
        self.protocol_attributes = {
            "protocol_family": "EB90",
            "frame_header": "0xEB90",
            "service_uuid": eb90.EB90_SERVICE_UUID,
            "notify_uuid": eb90.EB90_NOTIFY_UUID,
            "write_uuid": eb90.EB90_WRITE_UUID,
            "encryption": "None (big-endian uint16)",
            "last_command": f"0x{command:04X}",
        }

    def build_poll_command(self) -> bytes:
        """Return the realtime telemetry query frame."""
        return self._active_poll_cmd

    def build_init_commands(self) -> list[bytes]:
        """Return the init sequence sent once after connecting (mini program order)."""
        return [
            eb90.build_query(eb90.CMD_PARAMS),
            eb90.build_query(eb90.CMD_FLASH),
        ]

    def build_set_onoff_command(self, is_on: bool) -> bytes:
        return eb90.build_switch(is_on, 0)

    def build_clear_zero_command(self, clear_type: SocketClearType) -> bytes:
        """Build the real EB90 clear-data frame (0xF020, value 0x4352).

        Unlike the classic protocol, the EB90 variant has a single "clear all"
        command from the vendor mini program; it cannot clear energy/time/cost
        individually. Every clear button therefore sends this same frame.
        """
        return eb90.build_clear(eb90.CLEAR_ALL_VALUE)

    def _config_base(self) -> dict[str, Any]:
        """Return the cached socket config, or a safe vendor default."""
        return dict(self._config) if self._config else dict(eb90.DEFAULT_CONFIG)

    def build_set_cfg_meter_command(
        self,
        unit_price: float | None = None,
        power_threshold: int | None = None,
    ) -> bytes:
        """Write unit price using a read-modify-write of the full config frame."""
        price = unit_price if unit_price is not None else self.electric_price
        self.electric_price = price
        self.data.unit_price = price
        changes: dict[str, Any] = {"price_cents": int(round(price * 100))}
        if power_threshold is not None:
            self.power_limit = int(power_threshold)
            changes["overload_power"] = int(power_threshold)
        return eb90.build_set_config(self._config_base(), **changes)

    def build_set_power_limit_command(
        self,
        upper_limit: int,
        lower_limit: int = 0,
    ) -> bytes:
        """Write overload/alarm power (W) without clobbering other settings."""
        self.power_limit = int(upper_limit)
        self.data.power_limit = int(upper_limit)
        return eb90.build_set_config(
            self._config_base(), overload_power=int(upper_limit)
        )

    def build_set_power_on_status_command(self, status: PowerOnState) -> bytes:
        """Set relay state on power restoration via the config options bitfield.

        Mini program parseSettingData reads options as a 13-bit string:
            bit12 led_off, bits11-10 relay_status, bit9 over_under_voltage,
            bit8 overload_power_off, bits7-4 low_power_time,
            bit3 auto_rest_screen, bits2-0 backlight_level.
        relay_status: 2 = ON, 1 = OFF, 0 = restore previous (safe default).
        """
        self.data.power_on_status = status
        cfg = self._config_base()
        options = int(cfg.get("options", 0))
        power_on_bits = {PowerOnState.ON: 2, PowerOnState.OFF: 1,
                         PowerOnState.RESTORE: 0}.get(status, 0)
        # relay_status occupies bits 10-11 -> mask 0x0C00.
        options = (options & ~0x0C00) | ((power_on_bits & 0x3) << 10)
        return eb90.build_set_config(cfg, options=options)

    def build_set_inching_command(self, enable: bool, duration_seconds: int) -> bytes:
        """Set the countdown auto-off timer (点动定时).

        SAFETY: this must NEVER turn the relay on by itself. A config number
        change is not a user command to power the outlet. The vendor protocol
        couples countdown with a relay action on 0xF008, so to avoid changing
        relay state we echo the CURRENT state with the new countdown. Setting
        the value while the outlet is off therefore keeps it off.
        On-wire unit is 1/200 second (mini program parses getInt32/200).
        """
        self.data.inching_switch = enable
        self.data.inching_time = duration_seconds
        countdown_raw = int(duration_seconds * 200) if enable else 0
        # SAFETY: only touch the relay when it is currently ON. If the outlet
        # is off, return None so number.py skips the write entirely - editing
        # a config value must never power a connected device.
        if not self.data.is_on:
            _LOGGER.debug("Inching timer updated locally only (relay is OFF)")
            return None
        return eb90.build_switch(True, countdown_raw)

    @property
    def device_info(self) -> Any:
        info = super().device_info
        return info

"""DataUpdateCoordinator and BLE client manager for KKL BLE integration."""
from __future__ import annotations

import asyncio
from datetime import timedelta
import logging
import math
from typing import Any

from bleak import BleakClient
from bleak.exc import BleakError

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_TIMEOUT,
    DOMAIN,
    ISSC_CHAR_RX_UUID,
    ISSC_CHAR_TX_UUID,
    ISSC_SERVICE_UUID,
)
from .protocol import KKLBLEMeterSocket, KKLDeviceBase, chunk_frame
from .protocol.cloud_api import KKLCloudClient

_LOGGER = logging.getLogger(__name__)


class KKLDataUpdateCoordinator(DataUpdateCoordinator[KKLDeviceBase]):
    """Data update coordinator for KKL BLE devices."""

    def __init__(
        self,
        hass: HomeAssistant,
        device: KKLDeviceBase,
        token: str | None = None,
        scan_interval_sec: int = DEFAULT_SCAN_INTERVAL,
        config_entry: Any | None = None,
    ) -> None:
        """Initialize KKL BLE coordinator."""
        self.device = device
        self.mac = device.mac
        self.config_entry = config_entry
        self._client: BleakClient | None = None
        self._lock = asyncio.Lock()
        self._connect_lock = asyncio.Lock()
        self._connected = False
        self._is_connecting: bool = False
        self._cached_working_frame: bytes | None = None
        self._response_future: asyncio.Future[bytes] | None = None
        self._failed_poll_count: int = 0
        self._ble_device: Any | None = None
        self._has_fresh_advertisement: bool = False
        self._synced_registry_meta: tuple[str, str, str | None] | None = None
        self.cloud_client: KKLCloudClient | None = KKLCloudClient(token) if token else None
        self._rx_char_uuid: str = ISSC_CHAR_RX_UUID
        self._tx_char_uuid: str = ISSC_CHAR_TX_UUID

        # Register device update listener to notify HA entities
        self.device.register_callback(self._on_device_updated)

        # Restore persisted working frame from config_entry data/options to avoid probing on startup
        if self.config_entry:
            entry_data = getattr(self.config_entry, "data", {}) or {}
            entry_opts = getattr(self.config_entry, "options", {}) or {}
            stored_hex = entry_data.get("working_frame") or entry_opts.get("working_frame")
            if stored_hex and isinstance(stored_hex, str):
                try:
                    self._cached_working_frame = bytes.fromhex(stored_hex)
                    if hasattr(self.device, "_active_poll_cmd"):
                        self.device._active_poll_cmd = self._cached_working_frame
                    _LOGGER.debug(
                        "Restored persisted working frame for %s: %s",
                        self.mac,
                        stored_hex,
                    )
                except Exception as err:
                    _LOGGER.debug("Failed to restore working frame for %s: %s", self.mac, err)

        # Restore cumulative counters (on-time / energy) persisted across HA
        # restarts. Device counters restart from 0 after a power cycle, so the
        # stored high-water mark keeps the entities monotonic.
        self._last_persisted_duration: int = 0
        self._last_persisted_energy: float = 0.0
        if self.config_entry:
            entry_data = getattr(self.config_entry, "data", {}) or {}
            entry_opts = getattr(self.config_entry, "options", {}) or {}
            stored_duration = entry_data.get("eb_duration") or entry_opts.get("eb_duration")
            stored_energy = entry_data.get("eb_energy") or entry_opts.get("eb_energy")
            try:
                if stored_duration is not None:
                    self._last_persisted_duration = int(stored_duration)
                    if hasattr(self.device, "_persisted_duration"):
                        self.device._persisted_duration = self._last_persisted_duration
            except (TypeError, ValueError):
                pass
            try:
                if stored_energy is not None:
                    self._last_persisted_energy = float(stored_energy)
            except (TypeError, ValueError):
                pass

        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{self.mac}",
            update_interval=timedelta(seconds=scan_interval_sec),
        )

    def _async_persist_working_frame(self, frame: bytes) -> None:
        """Persist successful working frame into config_entry data to survive HA reboots."""
        if not self.config_entry or not frame:
            return
        entry_data = getattr(self.config_entry, "data", None)
        current_stored = entry_data.get("working_frame") if entry_data else None
        frame_hex = frame.hex()
        if current_stored == frame_hex:
            return
        try:
            new_data = dict(self.config_entry.data)
            new_data["working_frame"] = frame_hex
            self.hass.config_entries.async_update_entry(self.config_entry, data=new_data)
            _LOGGER.debug(
                "Persisted working frame %s into config entry for %s",
                frame_hex,
                self.mac,
            )
        except Exception as err:
            _LOGGER.debug(
                "Failed to persist working frame into config entry for %s: %s",
                self.mac,
                err,
            )

    def _persist_runtime_state(self, duration: int, energy: float) -> None:
        """Persist monotonic cumulative counters into the config entry.

        Throttled: only writes when on-time grew by >= 30 s or energy by
        >= 0.01 kWh, to avoid excessive config-entry writes each poll.
        """
        if not self.config_entry:
            return
        d_grew = duration - self._last_persisted_duration >= 30
        e_grew = energy - self._last_persisted_energy >= 0.01
        if not (d_grew or e_grew):
            return
        try:
            new_data = dict(self.config_entry.data)
            new_data["eb_duration"] = max(duration, self._last_persisted_duration)
            new_data["eb_energy"] = max(energy, self._last_persisted_energy)
            self.hass.config_entries.async_update_entry(self.config_entry, data=new_data)
            self._last_persisted_duration = new_data["eb_duration"]
            self._last_persisted_energy = new_data["eb_energy"]
        except Exception as err:
            _LOGGER.debug("Failed to persist runtime state for %s: %s", self.mac, err)

    def reset_runtime_state(self) -> None:
        """Reset persisted monotonic baselines after a device-side clear.

        Clearing the socket makes its counters return 0. Without resetting
        these baselines the next poll would restore the old high-water mark,
        so the clear button would appear to do nothing.
        """
        self._last_persisted_duration = 0
        self._last_persisted_energy = 0.0
        dev = self.device
        if hasattr(dev, "_persisted_duration"):
            dev._persisted_duration = 0
        data = getattr(dev, "data", None)
        if data is not None:
            data.energy = 0.0
            data.cost = 0.0
            data.co2_emission = 0.0
            data.duration = 0
        # Persist the cleared baselines so an HA restart keeps them at 0.
        if self.config_entry:
            try:
                new_data = dict(self.config_entry.data)
                new_data["eb_duration"] = 0
                new_data["eb_energy"] = 0.0
                self.hass.config_entries.async_update_entry(
                    self.config_entry, data=new_data
                )
            except Exception as err:
                _LOGGER.debug("Failed to persist cleared state for %s: %s", self.mac, err)

    def set_token(self, token: str | None) -> None:
        """Update cloud token dynamically."""
        if token and token.strip():
            self.cloud_client = KKLCloudClient(token.strip())
        else:
            self.cloud_client = None

    @callback
    def _on_device_updated(self) -> None:
        """Callback when device internal data is updated."""
        self._async_sync_device_registry()
        self.async_set_updated_data(self.device)

    def _async_sync_device_registry(self) -> None:
        """Update Home Assistant device registry with latest model, firmware and SN."""
        current_meta = (self.device.model, self.device.firmware_version, self.device.sn)
        if self._synced_registry_meta == current_meta:
            return
        try:
            from homeassistant.helpers import device_registry as dr
            dev_reg = dr.async_get(self.hass)
            device_entry = None
            entry_id = getattr(self.config_entry, "entry_id", None) if self.config_entry else None
            if entry_id and hasattr(dev_reg, "async_get_device_by_identifier"):
                try:
                    device_entry = dev_reg.async_get_device_by_identifier((DOMAIN, self.mac), entry_id)
                except Exception:
                    device_entry = None
            if not device_entry:
                device_entry = dev_reg.async_get_device(identifiers={(DOMAIN, self.mac)})
            if device_entry:
                clean_sn = self.device.sn.strip() if self.device.sn else ""
                sn_val = clean_sn if (clean_sn and clean_sn != self.mac and clean_sn != self.mac.replace(":", "")) else None
                dev_reg.async_update_device(
                    device_entry.id,
                    model=self.device.model,
                    sw_version=self.device.firmware_version,
                    serial_number=sn_val,
                )
                # Clean up legacy 'mac' connection if present, ensuring only 'bluetooth' remains
                if any(c_type == "mac" for c_type, _ in device_entry.connections):
                    new_conns = {
                        (c_type, c_id) for c_type, c_id in device_entry.connections if c_type != "mac"
                    }
                    new_conns.add((dr.CONNECTION_BLUETOOTH, self.mac))
                    device_entry.connections = new_conns
                self._synced_registry_meta = current_meta
        except Exception as err:
            _LOGGER.debug("Could not sync device registry for %s: %s", self.mac, err)

    def _discover_and_resolve_characteristics(self) -> tuple[str, str]:
        """Inspect GATT services to resolve RX (notify) and TX (write) characteristics."""
        rx_uuid = ISSC_CHAR_RX_UUID
        tx_uuid = ISSC_CHAR_TX_UUID

        if not self._client or not self._client.services:
            return rx_uuid, tx_uuid

        # EB90 sockets use a fixed FF00/FF01/FF02 layout. Prefer exact UUIDs.
        if getattr(self.device, "is_eb90", False):
            from .protocol import eb90
            rx_uuid = eb90.EB90_NOTIFY_UUID
            tx_uuid = eb90.EB90_WRITE_UUID
            self._rx_char_uuid = rx_uuid
            self._tx_char_uuid = tx_uuid
            _LOGGER.debug("Resolved EB90 GATT endpoints for %s: RX=%s TX=%s",
                          self.mac, rx_uuid, tx_uuid)
            return rx_uuid, tx_uuid

        _LOGGER.info("Connected to %s. Discovered GATT Services:", self.mac)
        matched_service = None
        for service in self._client.services:
            _LOGGER.info("  [Service] %s", service.uuid)
            for c in service.characteristics:
                _LOGGER.info(
                    "    [Char] %s (properties: %s, handle: %s)",
                    c.uuid,
                    c.properties,
                    c.handle,
                )
            if "49535343" in service.uuid.lower():
                matched_service = service

        if matched_service:
            chars = list(matched_service.characteristics)
            notify_chars = [c for c in chars if "notify" in c.properties or "indicate" in c.properties]
            write_chars = [c for c in chars if "write" in c.properties or "write-without-response" in c.properties]
            if notify_chars:
                rx_uuid = notify_chars[0].uuid
            if write_chars:
                # Prefer characteristic with write property if available
                write_preferred = [c for c in write_chars if "write" in c.properties]
                tx_uuid = write_preferred[0].uuid if write_preferred else write_chars[0].uuid

        self._rx_char_uuid = rx_uuid
        self._tx_char_uuid = tx_uuid
        _LOGGER.debug(
            "Resolved GATT endpoints for %s: RX=%s, TX=%s",
            self.mac,
            rx_uuid,
            tx_uuid,
        )
        return rx_uuid, tx_uuid

    @callback
    def handle_bluetooth_advertisement(
        self, service_info: BluetoothServiceInfoBleak, change: Any = None
    ) -> None:
        """Handle incoming Bluetooth advertisements from HA bluetooth scanner."""
        self.device.rssi = service_info.rssi
        if service_info.device:
            self._ble_device = service_info.device
            self._has_fresh_advertisement = True
        if service_info.advertisement.local_name:
            _LOGGER.debug(
                "Advertisement from %s (RSSI: %d, Name: %s)",
                self.mac,
                service_info.rssi,
                service_info.advertisement.local_name,
            )
        # Proactively trigger reconnect when fresh advertisement is heard after a disconnect
        if not self._connected and not self._is_connecting and service_info.device:
            self._ble_device = service_info.device
            self._has_fresh_advertisement = True
            self.hass.async_create_task(self.async_request_refresh())

    def _get_ble_device(self) -> Any:
        """Fetch fresh connectable BLE device from HA bluetooth manager."""
        clean_mac = self.mac.upper()

        dev = bluetooth.async_ble_device_from_address(
            self.hass, clean_mac, connectable=True
        )
        if dev is not None:
            self._ble_device = dev
            return dev

        dev_any = bluetooth.async_ble_device_from_address(
            self.hass, clean_mac, connectable=False
        )
        if dev_any is not None:
            self._ble_device = dev_any
            return dev_any

        # Fallback: scan all discovered BLE service info in HA
        from .protocol.crc import parse_mac_from_local_name
        for info in bluetooth.async_discovered_service_info(self.hass, connectable=False):
            if info.address.upper() == clean_mac:
                self._ble_device = info.device
                return info.device
            local_name = info.advertisement.local_name or ""
            if local_name.startswith("YUNM"):
                parsed = parse_mac_from_local_name(local_name)
                if parsed and parsed.upper() == clean_mac:
                    self._ble_device = info.device
                    return info.device

        if self._ble_device is not None:
            return self._ble_device

        _LOGGER.debug("BLE device %s waiting for fresh advertisement from HA bluetooth scanner", self.mac)
        return None

    async def async_connect(self) -> bool:
        """Establish BLE connection and enable notifications."""
        async with self._connect_lock:
            if self._connected and self._client and self._client.is_connected:
                return True

            ble_device = self._get_ble_device()
            if not ble_device:
                return False

            self._is_connecting = True
            # Clean up any stale client instance before connecting
            if self._client is not None:
                try:
                    if self._client.is_connected:
                        await self._client.disconnect()
                except Exception:
                    pass
                self._client = None

            try:
                _LOGGER.debug("Connecting to KKL BLE device %s...", self.mac)
                try:
                    from bleak_retry_connector import (
                        close_stale_connections_by_address,
                        establish_connection,
                        BleakClientWithServiceCache,
                    )
                    await close_stale_connections_by_address(self.mac)
                    self._client = await establish_connection(
                        BleakClientWithServiceCache,
                        ble_device,
                        self.device.name,
                        disconnected_callback=self._on_disconnected,
                        max_attempts=3,
                        use_services_cache=False,
                    )
                except ImportError:
                    self._client = BleakClient(
                        ble_device,
                        disconnected_callback=self._on_disconnected,
                        timeout=DEFAULT_TIMEOUT,
                    )
                    await self._client.connect()

                # Discover and resolve GATT endpoints
                rx_uuid, tx_uuid = self._discover_and_resolve_characteristics()

                # Subscribe to RX Notification Characteristic
                await self._client.start_notify(
                    rx_uuid, self._on_notification_received
                )
                # Brief delay after subscription before sending commands (matches miniprogram J(200))
                await asyncio.sleep(0.5)
                self._connected = True
                self._failed_poll_count = 0
                # Read RSSI straight from the active GATT connection. Advertising
                # usually stops while connected, so the advertisement callback
                # alone would leave the sensor stuck at "unknown".
                try:
                    conn_rssi = getattr(self._client, "rssi", None)
                    if conn_rssi is not None:
                        self.device.rssi = conn_rssi
                except Exception:
                    pass
                _LOGGER.debug("Connected and subscribed to %s (RX: %s, TX: %s)", self.mac, rx_uuid, tx_uuid)
                return True

            except (BleakError, asyncio.TimeoutError, Exception) as err:
                _LOGGER.warning("Failed to connect to %s: %s", self.mac, err)
                try:
                    from bleak_retry_connector import close_stale_connections_by_address
                    await close_stale_connections_by_address(self.mac)
                except Exception:
                    pass

                if self._client is not None:
                    try:
                        if self._client.is_connected:
                            await self._client.disconnect()
                    except Exception:
                        pass
                    self._client = None
                self._ble_device = None
                self._connected = False
                self._has_fresh_advertisement = False
                return False
            finally:
                self._is_connecting = False

    @callback
    def _on_disconnected(self, client: BleakClient) -> None:
        """Handle BLE disconnection."""
        _LOGGER.debug("Disconnected from KKL BLE device %s", self.mac)
        try:
            from bleak_retry_connector import close_stale_connections_by_address
            self.hass.async_create_task(close_stale_connections_by_address(self.mac))
        except Exception:
            pass

        self._connected = False
        self._client = None
        self._ble_device = None
        self._has_fresh_advertisement = False
        self.device.reassembler.reset()
        if self._response_future and not self._response_future.done():
            self._response_future.cancel()
        self._on_device_updated()

    @callback
    def _on_notification_received(self, sender: Any, data: bytearray) -> None:
        """Handle incoming notification chunk from device."""
        raw_bytes = bytes(data)
        _LOGGER.info(
            "Received BLE notification from %s (%d bytes): %s",
            self.mac,
            len(raw_bytes),
            raw_bytes.hex(),
        )
        full_payload = self.device.handle_notification_chunk(raw_bytes)
        if full_payload is None and len(raw_bytes) == 18 and raw_bytes.startswith(b"\xca\xc4"):
            # Single-chunk V5 raw telemetry format (04A5)
            try:
                self.device.parse_payload(raw_bytes)
                self.device.available = True
                self.device.notify_callbacks()
                full_payload = raw_bytes
            except Exception as err:
                _LOGGER.debug("Error parsing raw V5 notification for %s: %s", self.mac, err)

        if full_payload is not None:
            _LOGGER.info(
                "Successfully reassembled payload from %s (%d bytes): %s",
                self.mac,
                len(full_payload),
                full_payload.hex(),
            )
            if self._response_future and not self._response_future.done():
                self._response_future.set_result(full_payload)

    async def async_send_command(
        self,
        frame: bytes,
        wait_response: bool = True,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> bytes | None:
        """Send command frame over BLE in 20-byte chunks and optionally wait for response."""
        async with self._lock:
            if not await self.async_connect():
                _LOGGER.warning("Cannot send command: %s not connected", self.mac)
                return None

            chunks = chunk_frame(frame, chunk_size=20)
            if wait_response:
                loop = asyncio.get_running_loop()
                self._response_future = loop.create_future()
                self.device.reassembler.reset()

            # Determine characteristic and write mode
            tx_uuid = self._tx_char_uuid
            char = self._client.services.get_characteristic(tx_uuid) if self._client and self._client.services else None
            props = char.properties if char else []
            can_write = "write" in props
            can_write_nr = "write-without-response" in props
            if can_write and can_write_nr:
                prefer_response = True
            elif can_write:
                prefer_response = True
            else:
                prefer_response = False

            try:
                _LOGGER.info(
                    "Sending command frame to %s via %s (len=%d, %d chunks, response=%s): %s",
                    self.mac,
                    tx_uuid,
                    len(frame),
                    len(chunks),
                    prefer_response,
                    frame.hex(),
                )
                for idx, chunk in enumerate(chunks):
                    _LOGGER.debug(
                        "Writing chunk %d/%d to %s (response=%s): %s",
                        idx + 1,
                        len(chunks),
                        self.mac,
                        prefer_response,
                        chunk.hex(),
                    )
                    try:
                        await self._client.write_gatt_char(
                            tx_uuid, chunk, response=prefer_response
                        )
                    except (BleakError, Exception) as b_err:
                        if prefer_response:
                            _LOGGER.debug(
                                "Write with response failed for %s (%s), retrying chunk with response=False",
                                self.mac,
                                b_err,
                            )
                            try:
                                await self._client.write_gatt_char(
                                    tx_uuid, chunk, response=False
                                )
                            except (BleakError, Exception) as b_err2:
                                _LOGGER.warning(
                                    "Both write modes failed for %s: resp=True: %s, resp=False: %s",
                                    self.mac,
                                    b_err,
                                    b_err2,
                                )
                                raise
                        else:
                            raise
                    if len(chunks) > 1:
                        await asyncio.sleep(0.1)

                if wait_response and self._response_future:
                    response = await asyncio.wait_for(self._response_future, timeout=timeout)
                    return response

            except asyncio.TimeoutError:
                _LOGGER.warning("Timeout waiting for response from %s", self.mac)
                return None
            except (BleakError, Exception) as err:
                _LOGGER.warning("Error transmitting command to %s: %s", self.mac, err)
                self._connected = False
                if self._client is not None:
                    try:
                        await self._client.disconnect()
                    except Exception:
                        pass
                    self._client = None
                self._ble_device = None
                return None
            finally:
                self._response_future = None

        return None

    async def _async_update_eb90(self) -> KKLDeviceBase:
        """Poll an EB90-protocol socket (fixed FF00 GATT / 0xEB90 frames)."""
        from .protocol import eb90

        if not await self.async_connect():
            self._failed_poll_count += 1
            self.device.available = False
            raise UpdateFailed(
                f"EB90 socket {self.mac} could not be connected "
                f"({self._failed_poll_count} consecutive misses)"
            )

        # One-time init sequence mirroring the vendor mini program:
        # 0xF002 (params) then 0xF004 (flash), then start polling.
        if not getattr(self.device, "_initialized", False):
            init_cmds = self.device.build_init_commands()
            for idx, cmd in enumerate(init_cmds):
                # First init command is 0xF002 (config read). Wait for its
                # response so the config cache is populated before any setting
                # write; otherwise a write could fall back to defaults and
                # clobber the socket's real configuration.
                is_cfg_read = getattr(self.device, "is_eb90", False) and idx == 0
                await self.async_send_command(
                    cmd, wait_response=is_cfg_read, timeout=2.0 if is_cfg_read else 1.0
                )
                await asyncio.sleep(0.4)
            self.device._initialized = True

        # Poll relay state then live telemetry. Responses arrive via notify and
        # are folded into self.device by handle_notification_chunk -> parse_payload.
        await self.async_send_command(eb90.build_query(eb90.CMD_SWITCH),
                                      wait_response=False, timeout=1.0)
        await asyncio.sleep(0.15)
        response = await self.async_send_command(
            eb90.build_query(eb90.CMD_REALTIME), wait_response=True, timeout=3.0
        )

        # Refresh RSSI from the live connection every poll (advertising stops
        # while connected, so the advertisement callback is not sufficient).
        try:
            conn_rssi = getattr(self._client, "rssi", None)
            if conn_rssi is not None:
                self.device.rssi = conn_rssi
        except Exception:
            pass

        if response is not None:
            self._failed_poll_count = 0
            self._cached_working_frame = eb90.build_query(eb90.CMD_REALTIME)
        else:
            self._failed_poll_count += 1

        # Persist monotonic counters for the EB90 socket.
        self._persist_runtime_state(
            int(getattr(self.device.data, "duration", 0) or 0),
            float(getattr(self.device.data, "energy", 0.0) or 0.0),
        )
        return self.device

    async def _async_update_data(self) -> KKLDeviceBase:
        """Periodic update task to poll live socket telemetry directly via BLE."""
        # EB90 sockets use a fixed, known command set - no probing/cloud needed.
        if getattr(self.device, "is_eb90", False):
            return await self._async_update_eb90()

        # 1. Background cloud task: Token renewal & device SN mapping
        session = async_get_clientsession(self.hass)
        dynamic_bytecode = None
        if self.cloud_client:
            try:
                dev_label = f"{self.device.name} (SN: {self.device.sn or 'unknown'}, MAC: {self.mac})"
                await self.cloud_client.async_refresh_token(session, label=dev_label)
                dev_meta = await self.cloud_client.async_resolve_device_metadata(session, self.mac)
                if dev_meta:
                    if dev_meta.get("sn"):
                        self.device.sn = str(dev_meta["sn"])
                    if dev_meta.get("version") or dev_meta.get("soft_ver"):
                        self.device.firmware_version = str(dev_meta.get("version") or dev_meta.get("soft_ver"))
                    model_name = (
                        dev_meta.get("device_model")
                        or dev_meta.get("model")
                        or dev_meta.get("dev_type")
                        or dev_meta.get("devType")
                        or dev_meta.get("type")
                    )
                    if model_name:
                        self.device.model = str(model_name)
                    self._async_sync_device_registry()
                if self.device.sn and self.device.sn.startswith("KK"):
                    dynamic_bytecode = await self.cloud_client.async_fetch_sync_bytecode(session, self.device.sn)
            except Exception as err:
                _LOGGER.debug("Cloud sync check failed for %s: %s", self.mac, err)

        # 2. Build candidate frames: prioritize cached working frame, followed by probe presets
        candidate_frames: list[bytes] = []
        if self._cached_working_frame:
            candidate_frames.append(self._cached_working_frame)

        from .protocol.commands import (
            build_get_socket_data_cmd,
            create_long_frame,
        )

        # Standard probe presets covering all known KKL metering socket protocols:
        # 1. Mode 1 (XOR) V5 frame (YM-S1-BES V5, e.g. [0xab, 0xa3, 0xab])
        f_mode1_v5 = create_long_frame(self.mac, bytes([0xab, 0xa3, 0xab]), mode=1)
        # 2. Mode 1 (XOR) V4 frame (YM-S1-BES V4, e.g. [0xd3, 0xdb, 0xd3])
        f_mode1_v4 = create_long_frame(self.mac, bytes([0xd3, 0xdb, 0xd3]), mode=1)
        # 3. Raw short frames (YM-S1-BE V5)
        f_raw_v5 = bytes([0xb1, 0xb0, 0xb1])
        f_raw_v5_alt = bytes([0xb8, 0xb0, 0xb8])
        # 4. Standard Opcode 0x01 candidate
        f_cmd1_mode1 = create_long_frame(self.mac, bytes([0x01]), mode=1)
        # 5. Alternate modes
        f_mode1_v4_mode0 = create_long_frame(self.mac, bytes([0xd3, 0xdb, 0xd3]), mode=0)
        f_mode1_v4_mode3 = create_long_frame(self.mac, bytes([0xd3, 0xdb, 0xd3]), mode=3)

        probe_candidates = [
            f_mode1_v5,
            f_mode1_v4,
            f_raw_v5,
            f_raw_v5_alt,
            f_cmd1_mode1,
            f_mode1_v4_mode0,
            f_mode1_v4_mode3,
        ]

        for f in probe_candidates:
            if f not in candidate_frames:
                candidate_frames.append(f)

        if dynamic_bytecode:
            dyn_bytes = bytes(dynamic_bytecode)
            if dyn_bytes not in candidate_frames:
                candidate_frames.append(dyn_bytes)
            f_dyn = create_long_frame(self.mac, dyn_bytes, mode=1)
            if f_dyn not in candidate_frames:
                candidate_frames.append(f_dyn)

        max_misses = max(3, math.ceil(30.0 / self.update_interval.total_seconds()))

        if not await self.async_connect():
            self._failed_poll_count += 1
            if self._cached_working_frame is not None and self._failed_poll_count < max_misses:
                _LOGGER.debug(
                    "Transient BLE connection miss for %s (%d/%d), retaining active state",
                    self.mac,
                    self._failed_poll_count,
                    max_misses,
                )
                return self.device

            self.device.available = False
            raise UpdateFailed(
                f"KKL BLE device {self.mac} could not be connected ({self._failed_poll_count} consecutive misses)"
            )

        response = None
        for frame in candidate_frames:
            is_cached = frame == self._cached_working_frame
            # Dual-tier timeout:
            # - Cached working frame: 3.5s timeout for network jitter and BLE ARQ retries.
            # - Unverified probe frame: 2 attempts with 1.5s timeout to survive single-packet RF drops.
            attempts = 1 if is_cached else 2
            timeout = 3.5 if is_cached else 1.5

            for attempt in range(attempts):
                response = await self.async_send_command(frame, wait_response=True, timeout=timeout)
                if response is not None:
                    break
                if not is_cached and attempt < attempts - 1:
                    _LOGGER.debug(
                        "Probe attempt %d for %s timed out (%s), retrying before advancing...",
                        attempt + 1,
                        self.mac,
                        frame.hex(),
                    )
                    await asyncio.sleep(0.05)

            if response is not None:
                self._cached_working_frame = frame
                if hasattr(self.device, "_active_poll_cmd"):
                    self.device._active_poll_cmd = frame
                self._async_persist_working_frame(frame)
                _LOGGER.info(
                    "Successfully received live BLE response for %s with frame %s (protocol locked)",
                    self.mac,
                    frame.hex(),
                )
                break

        if response is not None:
            self.device.parse_payload(response)
            self.device.available = True
            self._failed_poll_count = 0

            # Auto-detect firmware version and model dynamically from protocol response signature
            if len(response) == 18 or response.startswith(b"\xca\xc4"):
                self.device.firmware_version = "V5"
                self.device.model = "YM-S1-BE"
                self.device.protocol_mode = "Raw V5 (明文短幀)"
                self.device.protocol_attributes = {
                    "protocol_family": "Raw",
                    "frame_header": "0xCAC4",
                    "encryption": "None (明文)",
                    "model": "YM-S1-BE",
                    "firmware": "V5",
                    "payload_length": len(response),
                }
            elif len(response) >= 28:
                self.device.model = "YM-S1-BES"
                if len(response) >= 32 and response[2] != 0:
                    mask = response[2]
                    unmasked_b = bytes([b ^ mask for b in response])
                    if len(unmasked_b) > 30 and unmasked_b[30] in (4, 5):
                        self.device.firmware_version = f"V{unmasked_b[30]}"
                if not self.device.firmware_version or self.device.firmware_version == "unknown":
                    self.device.firmware_version = "V5" if self._cached_working_frame == f_mode1_v5 else "V4"
                self.device.protocol_mode = f"Mode 1 {self.device.firmware_version} (遮罩長幀)"
                self.device.protocol_attributes = {
                    "protocol_family": "Mode 1",
                    "frame_header": "0xECED",
                    "encryption": "XOR Mask + CRC16",
                    "model": "YM-S1-BES",
                    "firmware": self.device.firmware_version,
                    "payload_length": len(response),
                }

            self._async_sync_device_registry()

            _LOGGER.info(
                "Live BLE telemetry from %s: %s V, %s W, %s kWh",
                self.mac,
                self.device.data.voltage,
                self.device.data.power,
                self.device.data.energy,
            )

            # Keep connection alive for all devices to optimize polling speed
            # and prevent GATT Error -2 from proxy rapid reconnects.
            
            return self.device

        # Handle transient polling failures (dropped packets) gracefully without disconnecting
        self._failed_poll_count += 1
        if self._cached_working_frame is not None and self._failed_poll_count < max_misses:
            _LOGGER.debug(
                "Transient BLE poll miss for %s (%d/%d), retaining active state (connection kept alive)",
                self.mac,
                self._failed_poll_count,
                max_misses,
            )
            return self.device

        # If failures exceed 3 * max_misses, clear cached frame to allow re-negotiation
        if self._failed_poll_count >= max_misses * 3:
            _LOGGER.warning(
                "Extended poll failures for %s (%d misses); clearing working frame cache to allow re-negotiation",
                self.mac,
                self._failed_poll_count,
            )
            self._cached_working_frame = None
            if hasattr(self.device, "_active_poll_cmd"):
                self.device._active_poll_cmd = None

        # If BLE communication failed consecutively beyond tolerance, disconnect to clear proxy state
        await self.async_disconnect()
        self.device.available = False
        raise UpdateFailed(f"KKL BLE device {self.mac} did not respond to Bluetooth query ({self._failed_poll_count} consecutive misses)")

    async def async_disconnect(self) -> None:
        """Disconnect BLE client."""
        async with self._lock:
            async with self._connect_lock:
                if self._client:
                    try:
                        if self._client.is_connected:
                            try:
                                await self._client.stop_notify(self._rx_char_uuid)
                            except Exception:
                                pass
                            await self._client.disconnect()
                    except Exception as err:
                        _LOGGER.debug("Error while disconnecting %s: %s", self.mac, err)
                    finally:
                        self._client = None
                        self._connected = False
                        self._ble_device = None
            try:
                from bleak_retry_connector import close_stale_connections_by_address
                await close_stale_connections_by_address(self.mac)
            except Exception:
                pass

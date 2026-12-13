"""Config flow for KKL BLE integration."""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.core import callback
try:
    from homeassistant.data_entry_flow import FlowResult, section
except ImportError:
    from homeassistant.data_entry_flow import FlowResult  # type: ignore[no-redef]
    section = None  # type: ignore[assignment]
from homeassistant.helpers import selector
import homeassistant.helpers.config_validation as cv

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
from .protocol.crc import parse_mac_from_local_name

_LOGGER = logging.getLogger(__name__)

# Human-readable device-type labels shown in the config flow. The stored value
# stays the StrEnum value, so existing configurations are unaffected.
DEVICE_TYPE_LABELS: dict[str, str] = {
    KKLDeviceType.SOCKET.value: "KKL 计量插座（经典协议）",
    KKLDeviceType.EB_SOCKET.value: "KKL 计量插座（EB90 协议 / FF00）",
    KKLDeviceType.MULTIPLE.value: "多路开关",
    KKLDeviceType.METER.value: "电表",
    KKLDeviceType.AIR_CONTROLLER.value: "空调红外控制器",
    KKLDeviceType.BATTERY_CHARGER.value: "电池充电器",
    KKLDeviceType.SENSOR.value: "环境/水浸传感器",
}


class KKLConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for KKL BLE."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize flow."""
        self._mac: str | None = None
        self._name: str | None = None
        self._discovered_devices: dict[str, BluetoothServiceInfoBleak] = {}

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> FlowResult:
        """Handle Bluetooth discovery."""
        local_name = discovery_info.advertisement.local_name or ""
        mac = parse_mac_from_local_name(local_name) or discovery_info.address
        mac = mac.upper()

        await self.async_set_unique_id(mac)
        self._abort_if_unique_id_configured()

        self._mac = mac
        self._name = f"KKL Socket {mac[-5:].replace(':', '')}"
        self.context["title_placeholders"] = {"name": self._name}
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Confirm device setup and configure initial settings."""
        errors: dict[str, str] = {}

        if user_input is not None:
            data = dict(user_input)
            optional = data.pop("optional_settings", None)
            if isinstance(optional, dict):
                data.update(optional)

            return self.async_create_entry(
                title=self._name or f"KKL Socket {self._mac[-5:].replace(':', '')}",
                data={
                    CONF_MAC: self._mac,
                    CONF_SN: data.get(CONF_SN, "").strip(),
                    CONF_PIN: data.get(CONF_PIN, "").strip(),
                    CONF_TOKEN: data.get(CONF_TOKEN, "").strip(),
                    CONF_DEVICE_TYPE: data.get(CONF_DEVICE_TYPE, KKLDeviceType.SOCKET.value),
                    CONF_ELECTRIC_PRICE: data.get(CONF_ELECTRIC_PRICE, DEFAULT_ELECTRIC_PRICE),
                    CONF_POWER_LIMIT: data.get(CONF_POWER_LIMIT, DEFAULT_POWER_LIMIT),
                    CONF_SCAN_INTERVAL: data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
                },
            )

        fields: dict[Any, Any] = {
            vol.Required(CONF_DEVICE_TYPE, default=KKLDeviceType.SOCKET.value): vol.In(
                {
                    t.value: DEVICE_TYPE_LABELS.get(t.value, t.value)
                    for t in KKLDeviceType
                }
            ),
            vol.Optional(CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=5,
                    max=3600,
                    step=1,
                    unit_of_measurement="s",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
        }
        optional_fields: dict[Any, Any] = {
            vol.Optional(CONF_SN, default=""): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.TEXT)
            ),
            vol.Optional(CONF_TOKEN, default=""): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.TEXT)
            ),
            vol.Optional(CONF_PIN, default=""): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.TEXT)
            ),
        }

        if section is not None:
            fields[vol.Optional("optional_settings")] = section(
                vol.Schema(optional_fields),
                {"collapsed": True},
            )
        else:
            fields.update(optional_fields)

        return self.async_show_form(
            step_id="confirm",
            data_schema=vol.Schema(fields),
            description_placeholders={"name": self._name or self._mac},
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle user-initiated setup flow."""
        errors: dict[str, str] = {}

        # Scan for nearby KKL BLE devices
        current_addresses = self._async_current_ids()
        for discovery_info in bluetooth.async_discovered_service_info(self.hass, connectable=False):
            local_name = discovery_info.advertisement.local_name or ""
            mac = parse_mac_from_local_name(local_name) or discovery_info.address
            mac = mac.upper()
            if mac not in current_addresses and (local_name.startswith("YUNM") or "YUNM" in local_name):
                self._discovered_devices[mac] = discovery_info

        if user_input is not None:
            selected_mac = user_input.get(CONF_MAC)
            if selected_mac == "manual":
                return await self.async_step_manual()

            if selected_mac:
                self._mac = selected_mac.upper()
                await self.async_set_unique_id(self._mac)
                self._abort_if_unique_id_configured()
                self._name = f"KKL Socket {self._mac[-5:].replace(':', '')}"
                return await self.async_step_confirm()

        device_options = {
            mac: f"{info.advertisement.local_name or mac} ({mac}, RSSI: {info.rssi} dBm)"
            for mac, info in self._discovered_devices.items()
        }
        device_options["manual"] = "Manually enter MAC address / 手動輸入 MAC 地址"

        schema = vol.Schema({vol.Required(CONF_MAC): vol.In(device_options)})
        return self.async_show_form(
            step_id="user",
            data_schema=schema,
            errors=errors,
        )

    async def async_step_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle manual entry of MAC address."""
        errors: dict[str, str] = {}

        if user_input is not None:
            raw_mac = user_input[CONF_MAC].strip().upper()
            clean_mac = raw_mac.replace("-", ":")
            if len(clean_mac.replace(":", "")) == 12:
                if ":" not in clean_mac:
                    clean_mac = ":".join(clean_mac[i : i + 2] for i in range(0, 12, 2))
                self._mac = clean_mac
                await self.async_set_unique_id(self._mac)
                self._abort_if_unique_id_configured()
                self._name = f"KKL Socket {self._mac[-5:].replace(':', '')}"
                return await self.async_step_confirm()
            else:
                errors[CONF_MAC] = "invalid_mac"

        # Device type is chosen in the confirm step (shared by discovery and
        # manual flows), using {value: label} so voluptuous validates the key.
        schema = vol.Schema({vol.Required(CONF_MAC): str})
        return self.async_show_form(
            step_id="manual",
            data_schema=schema,
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        """Create options flow handler."""
        return KKLOptionsFlowHandler()


class KKLOptionsFlowHandler(config_entries.OptionsFlow):
    """Handle options flow for KKL BLE."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Manage configuration options."""
        entry = self.config_entry
        options = dict(entry.options) if entry and getattr(entry, "options", None) else {}
        data = dict(entry.data) if entry and getattr(entry, "data", None) else {}

        current_sn = str(options.get(CONF_SN) or data.get(CONF_SN) or "")
        current_pin = str(options.get(CONF_PIN) or data.get(CONF_PIN) or "")
        current_token = str(options.get(CONF_TOKEN) or data.get(CONF_TOKEN) or "")
        current_interval = int(options.get(CONF_SCAN_INTERVAL) or data.get(CONF_SCAN_INTERVAL) or DEFAULT_SCAN_INTERVAL)

        if user_input is not None:
            new_data = dict(user_input)
            optional = new_data.pop("optional_settings", None)
            if isinstance(optional, dict):
                new_data.update(optional)
            else:
                new_data.setdefault(CONF_SN, current_sn)
                new_data.setdefault(CONF_TOKEN, current_token)
                new_data.setdefault(CONF_PIN, current_pin)
            return self.async_create_entry(title="", data=new_data)

        has_configured_optional = bool(current_sn or current_token or current_pin)
        fields: dict[Any, Any] = {
            vol.Optional(CONF_SCAN_INTERVAL, default=current_interval): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=5,
                    max=3600,
                    step=1,
                    unit_of_measurement="s",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
        }
        optional_fields: dict[Any, Any] = {
            vol.Optional(CONF_SN, default=current_sn): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.TEXT)
            ),
            vol.Optional(CONF_TOKEN, default=current_token): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.TEXT)
            ),
            vol.Optional(CONF_PIN, default=current_pin): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.TEXT)
            ),
        }

        if section is not None:
            fields[vol.Optional("optional_settings")] = section(
                vol.Schema(optional_fields),
                {"collapsed": not has_configured_optional},
            )
        else:
            fields.update(optional_fields)

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(fields),
        )

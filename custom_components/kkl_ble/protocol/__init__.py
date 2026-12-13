"""KKL Protocol package exports."""
from .commands import (
    SocketData,
    build_clear_zero_cmd,
    build_get_socket_data_cmd,
    build_set_cfg_meter_cmd,
    build_set_inching_cmd,
    build_set_onoff_cmd,
    build_set_power_limit_cmd,
    build_set_power_on_status_cmd,
    parse_socket_data_payload,
)
from .crc import compute_kkl_crc16, derive_mac_params, parse_mac_from_local_name
from . import eb90
from .devices import (
    EB90SocketDevice,
    KKLBLEAirController,
    KKLBLEBatteryCharger,
    KKLBLEMeterSocket,
    KKLBLEMultipleSwitch,
    KKLBLEPowerMeter,
    KKLBLESensor,
    KKLDeviceBase,
)
from .framing import (
    FrameReassembler,
    aes_ecb_decrypt,
    aes_ecb_encrypt,
    chunk_frame,
    create_long_frame,
    decrypt_rx_payload,
    encrypt_payload_v2,
)

__all__ = [
    "compute_kkl_crc16",
    "derive_mac_params",
    "parse_mac_from_local_name",
    "create_long_frame",
    "chunk_frame",
    "FrameReassembler",
    "aes_ecb_encrypt",
    "aes_ecb_decrypt",
    "encrypt_payload_v2",
    "decrypt_rx_payload",
    "SocketData",
    "build_get_socket_data_cmd",
    "build_set_onoff_cmd",
    "build_clear_zero_cmd",
    "build_set_cfg_meter_cmd",
    "build_set_power_limit_cmd",
    "build_set_power_on_status_cmd",
    "build_set_inching_cmd",
    "parse_socket_data_payload",
    "KKLDeviceBase",
    "KKLBLEMeterSocket",
    "EB90SocketDevice",
    "eb90",
    "KKLBLEMultipleSwitch",
    "KKLBLEPowerMeter",
    "KKLBLEAirController",
    "KKLBLEBatteryCharger",
    "KKLBLESensor",
]

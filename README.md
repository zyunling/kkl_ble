# 蓝牙计量插座（KKL BLE）

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://github.com/hacs/integration)
[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-2024.4%2B-blue.svg)](https://www.home-assistant.io/)
[![本地轮询](https://img.shields.io/badge/IoT%20Class-Local%20Polling-brightgreen.svg)](https://www.home-assistant.io/blog/2016/02/12/classifying-the-internet-of-things/#classifiers)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

用于 Home Assistant 的 **控控乐 / 云牧（KKL / Yunmu）蓝牙计量插座**本地集成。

**100% 本地 BLE 通信**，无需微信 Token、无需云端、无需 SN/PIN，支持 ESPHome 蓝牙代理，秒级刷新。

> 📖 完整安装步骤与常见问题见 **[安装说明.md](安装说明.md)**

---

## 主要功能

- **纯本地离线**：直接与插座通过蓝牙通信，无外网依赖。
- **多协议 / 多型号**：自动识别经典协议（`0xECED`、`0xCAC4`）与本版本新增的 **EB90 协议**（`0xEB90`，`FF00/FF01/FF02` 服务）。
- **数据完整**：电压、电流、功率、功率因数、频率、累计电量、累计金额、通电时长、碳排放、信号强度（RSSI）。
- **能源仪表板**：累计电量传感器可直接接入 HA 能源面板。
- **控制与设定**：继电器开关、通电默认状态、告警功率、电费单价、点动时长、电量/时长/金额清零。
- **连接稳定**：工作帧缓存、双级超时、保活机制，适配 ESPHome 蓝牙代理。

## 支持型号

| 型号 | 硬件版本 | 协议 | 帧长 | 加密 |
|:---|:---:|:---:|:---:|:---|
| YM-S1-BES | V5 | Mode 1 V5 | 38 字节 | XOR + CRC16 |
| YM-S1-BES | V4 | Mode 1 V4 | 38 字节 | XOR + CRC16 |
| YM-S1-BE | V5 | Raw V5 | 18 字节 | 明文 |
| EB90 插座 | — | EB90（`0xEB90`） | 44 字节 | 校验和 |

> 插座广播名以 `YUNM` 开头。

---

## 安装

### 方法一：集成市场（推荐，无需 HACS）

1. HA → **设置 → 设备与服务 → 添加集成**。
2. 左下角 **添加存储库**，填入：`https://github.com/zyunling/kkl_ble`，类别选 **集成**。
3. 搜索 **蓝牙计量插座**，下载安装；若提示风险勾选"我了解风险"。
4. 重启 HA 后再次搜索并添加集成。

### 方法二：HACS

HACS → 右上角三点 → **自定义存储库** → 填入上述仓库地址、类别 **Integration** → 搜索 **蓝牙计量插座** → 下载 → 重启 HA。

### 方法三：手动

下载仓库，把 `custom_components/kkl_ble/` 复制到 HA 配置目录的 `custom_components/` 下，重启 HA。

更多细节见 **[安装说明.md](安装说明.md)**。

---

## 添加集成

1. **设置 → 设备与服务 → 添加集成**，搜索 **蓝牙计量插座**（旧版本搜索 "KKL BLE"）。
2. 选择蓝牙设备（广播名 `YUNM...`），或手动输入 MAC。
3. **设备类型**：
   - 普通插座 → `KKL 计量插座（经典协议）`
   - 一直"协商中"、传感器不可用 → `KKL 计量插座（EB90 协议 / FF00）`
4. 提交完成。Token / SN / PIN 全部留空即可。

## 可用实体

| 类型 | 实体 |
|---|---|
| 传感器 | 电压 / 电流 / 功率 / 功率因数 / 频率 / 累计电量 / 累计金额 / 通电时长 / 碳排放 / 信号强度 / 解码模式 |
| 开关 | 插座通断 |
| 数值 | 电费单价 / 告警功率 / 点动时长 |
| 选择 | 通电默认状态（开 / 关 / 记忆） |
| 按钮 | 电量清零 / 时长清零 / 金额清零 / 全部清零 |

## 常见问题

**Q：添加后全部"不可用"、解码模式显示"协商中"？**
A：设备类型选错。删除条目，重加并选 EB90 类型。

**Q：信号强度 unknown？**
A：本版本已从连接读取。若仍 unknown，检查蓝牙适配器与距离（正常 -40 ~ -80 dBm）。

**Q：通电时长比实际短？**
A：该值是插座**自上次清零以来的累计**，非"今天开始使用"计时；本版本会保持单调并在 HA 重启后保留。

**Q：需要 Token / SN / PIN 吗？**
A：不需要，全部留空即可纯本地运行。

---

仓库地址：https://github.com/zyunling/kkl_ble

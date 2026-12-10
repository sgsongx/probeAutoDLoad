# ProbeAutoDLoad

嵌入式微控制器（MCU）批量自动识别接入与多固件烧录上位机上下文。面向产线治具与实验室批量烧录场景，统一管理不同调试探针驱动并自动执行“接入识别 ➔ 擦除 ➔ 多固件烧录 ➔ 断开等待”闭环。

## Language

### 硬件与目标

**Probe（调试探针）**:
连接上位机与目标电路板的物理调试器硬件（如 J-Link、CMSIS-DAP、ST-Link）。
_Avoid_: Emulator, burner, adapter

**Target MCU（目标微控制器）**:
待识别接入并写入固件的微控制器芯片实例（由具体型号如 `STM32F407VG`、`nRF52840` 标识）。
_Avoid_: Device, chip, board

**Transport Protocol（传输协议）**:
**Probe** 与 **Target MCU** 之间的物理调试总线协议，如 `SWD` 或 `JTAG`。
_Avoid_: Interface, wire mode, bus

### 烧录配置

**Firmware Image（固件镜像）**:
单个待写入 Flash 的程序文件条目，包含文件路径、格式（`.bin` / `.hex` / `.elf` / `.s37` 等）、起始烧录地址及启用状态。一次任务可包含多个有序的 **Firmware Image**。
_Avoid_: Binary, ROM, file

**Erase Mode（擦除方式）**:
写入 **Firmware Image** 前对 **Target MCU** Flash 执行的擦除策略，包括扇区按需擦除（`sector`）、全片擦除（`chip`）、解锁批量全擦（`mass`）以及不预先擦除（`none`）。
_Avoid_: Clear mode, format mode

**Common Config（公共烧录配置）**:
所有驱动共享的标准参数集合，包含 **Target MCU** 型号、**Transport Protocol**、通信时钟速率（kHz）、**Erase Mode** 以及有序 **Firmware Image** 列表。
_Avoid_: Global settings, base options

**Driver Config（驱动专属配置）**:
特定 **Probe Driver** 独有的附加参数集合（如 J-Link 序列号与供电控制、pyOCD 的 CMSIS-Pack 路径与连接模式、OpenOCD 的接口/目标脚本路径），由驱动声明的参数模式（Schema）进行描述与校验。
_Avoid_: Extra args, custom kwargs

### 驱动与批量引擎

**Probe Driver（探针驱动）**:
封装特定调试生态（如 J-Link、pyOCD、OpenOCD）的深层模块，对外仅暴露参数模式声明、**Target MCU** 在位探测以及擦除与多固件烧录能力。
_Avoid_: Plugin, wrapper, service

**Batch Session（批量烧录会话）**:
操作员点击“开始”后启动的连续自动作业周期，直至点击“停止”结束；一个 **Batch Session** 由若干连续的 **Flash Cycle** 组成。
_Avoid_: Job, task, thread

**Flash Cycle（单板烧录周期）**:
在一次 **Batch Session** 内针对单颗 **Target MCU** 完成的完整闭环过程：等待接入 ➔ 识别稳定接入 ➔ 执行擦除与多固件烧录 ➔ 等待物理断开 ➔ 归位等待下一颗 **Target MCU**。
_Avoid_: Round, iteration, loop

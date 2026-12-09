# 探针驱动扩展开发指南

系统通过 **Schema 驱动的探针缝隙（Schema-Driven Probe Driver Seam）** 实现驱动层与引擎/UI 的彻底解耦。新增一种调试器驱动（例如 `STM32_Programmer_CLI`、`esptool`、`wlink` 等）只需 **2 个步骤**，**无需修改 `engine.py`、`app.py` 或任何前端 HTML/JS 代码**。

---

## 步骤 1：继承 `ProbeDriver` 实现驱动模块

在 `src/probe_auto_dload/drivers/` 下新建驱动文件（例如 `stlink_cli.py`），声明支持的协议、擦除方式、`config_schema()`，并实现 `probe_target()` 与 `erase_and_flash()` 两个方法：

```python
from collections.abc import Callable
import time
from typing import Any

from probe_auto_dload.drivers.base import (
    CommandRunner,
    ConfigFieldSpec,
    FieldType,
    FlashExecutionResult,
    ProbeDriver,
    SelectOption,
    SubprocessCommandRunner,
    TargetPresence,
)
from probe_auto_dload.models import CommonConfig, EraseMode, TransportProtocol


class StLinkCliDriver(ProbeDriver):
    driver_id = "stlink_cli"
    display_name = "STM32CubeProgrammer"
    description = "基于 ST 官方 STM32_Programmer_CLI 的批量烧录驱动"
    supported_protocols = (TransportProtocol.SWD, TransportProtocol.JTAG)
    supported_erase_modes = (EraseMode.SECTOR, EraseMode.CHIP, EraseMode.MASS, EraseMode.NONE)

    def __init__(self, *, command_runner: CommandRunner | None = None) -> None:
        self._runner = command_runner or SubprocessCommandRunner()

    def config_schema(self) -> tuple[ConfigFieldSpec, ...]:
        return (
            ConfigFieldSpec(
                key="cli_path",
                label="STM32_Programmer_CLI 路径",
                field_type=FieldType.PATH,
                default="STM32_Programmer_CLI",
                required=True,
                help_text="指定可执行文件路径",
            ),
            ConfigFieldSpec(
                key="reset_mode",
                label="复位连接模式",
                field_type=FieldType.SELECT,
                default="HWrst",
                options=(
                    SelectOption("SWrst", "软件复位 (SWrst)"),
                    SelectOption("HWrst", "硬件复位 (HWrst)"),
                ),
            ),
            ConfigFieldSpec(
                key="verify",
                label="写入后校验 (-v)",
                field_type=FieldType.BOOLEAN,
                default=True,
            ),
        )

    def probe_target(
        self, common: CommonConfig, driver_config: dict[str, Any]
    ) -> TargetPresence:
        exe = driver_config["cli_path"]
        port = f" port={common.protocol.value.upper()} freq={common.speed_khz} reset={driver_config['reset_mode']}"
        res = self._runner.run([exe, "-c", port], timeout_sec=8.0)
        if res.returncode != 0:
            return TargetPresence(connected=False, detail="未检测到 STM32 目标")
        return TargetPresence(connected=True, detail="STM32 已连接")

    def erase_and_flash(
        self,
        common: CommonConfig,
        driver_config: dict[str, Any],
        emit_log: Callable[[str], None] | None = None,
    ) -> FlashExecutionResult:
        started = time.monotonic()
        exe = driver_config["cli_path"]
        args = [
            exe,
            "-c",
            f"port={common.protocol.value.upper()}",
            f"freq={common.speed_khz}",
            f"reset={driver_config['reset_mode']}",
        ]
        if common.erase_mode in (EraseMode.CHIP, EraseMode.MASS):
            args.extend(["-e", "all"])
        for fw in common.active_firmwares:
            args.extend(["-w", fw.path])
            if fw.address is not None:
                args.append(fw.address_hex)
        if driver_config["verify"]:
            args.append("-v")
        args.append("-rst")

        res = self._runner.run(args, timeout_sec=120.0)
        if emit_log and res.combined_output:
            emit_log(res.combined_output)
        ok = res.returncode == 0
        return FlashExecutionResult(
            success=ok,
            erased=ok and common.erase_mode is not EraseMode.NONE,
            flashed_files=tuple(fw.path for fw in common.active_firmwares) if ok else (),
            duration_sec=time.monotonic() - started,
            message="烧录完成" if ok else "STM32_Programmer_CLI 执行失败",
        )
```

---

## 步骤 2：注册到 `create_default_registry()`

在 `src/probe_auto_dload/drivers/__init__.py` 中添加一行注册：

```python
registry.register(StLinkCliDriver())
```

完成后启动上位机：
- 顶部驱动切换栏自动出现 **STM32CubeProgrammer** 标签页；
- 左侧驱动专属配置区自动渲染路径选择器（带“浏览...”按钮）、下拉选择框与布尔复选框；
- `DriverRegistry` 自动完成必填项、枚举值与协议兼容性校验；
- 预设保存/加载与靶机仿真联调自动对该新驱动生效。

---

## 驱动实现关键注意事项

1. **`probe_target()` 必须反映实时物理在位状态**：切勿复用带有缓存连接态的长连接句柄，否则在 `WAITING_DISCONNECT` 阶段拔掉目标芯片时可能误判芯片仍在位。
2. **非阻塞失败**：当未插探针或未接目标芯片时，`probe_target()` 必须在数秒内返回 `TargetPresence(connected=False, ...)`，严禁在控制台阻塞等待用户输入（如 pyOCD 须传 `-W` / `blocking=False`，J-Link 须传 `-NoGui 1 -ExitOnError 1`）。
3. **区分“目标未接入”与“工具链致命错误”**：
   - 目标未上电或 SWD 未接触 ➔ 返回 `TargetPresence(connected=False)`；
   - 可执行文件不存在 ➔ 抛出 `DriverExecutionError`，使引擎立即进入 `ERROR` 状态提示用户修正路径。

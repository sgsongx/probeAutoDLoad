# 系统架构设计说明

## 1. 架构目标与核心原则

ProbeAutoDLoad 围绕三项核心工程准则构建：

1. **深模块设计（Deep Modules）**：复杂的工具链命令拼装、SDK 会话生命周期管理、Windows 路径 Tcl 转义、多固件同扇区合并写入以及接触防抖轮询全部封装在各自模块内部，对外仅暴露极窄且稳定的接口。
2. **高内聚、低耦合（High Cohesion, Low Coupling）**：
   - 核心领域层（`models.py`、`registry.py`、`engine.py`）对 FastAPI、WebSocket 及前端完全零依赖，可独立嵌入任何 CLI、自动化产线脚本或原生桌面壳。
   - 引擎与前端均不依赖具体驱动子类（如 `JLinkDriver`），仅通过 `DriverRegistry` 与 `ProbeDriver` 抽象契约交互。
3. **测试驱动与边界可替换（Seam-Oriented TDD）**：仅在真实系统边界（外部子进程 `CommandRunner`、第三方硬件 C/USB SDK 网关）设置依赖注入端口，拒绝在内部业务模块间打桩（Mock），确保重构不影响测试稳定性。

---

## 2. 模块拓扑与依赖流向

```mermaid
flowchart TD
    UI["Web 工业烧录工作台 (index.html / app.js)"]
    API["FastAPI 宿主服务 (web/app.py)"]
    Profiles["预设方案持久化 (profiles.py)"]
    Engine["批量自动烧录引擎 (engine.py)"]
    Registry["声明式驱动注册表 (registry.py)"]
    Models["领域值对象与配置校验 (models.py)"]
    Base["ProbeDriver 抽象接口 (drivers/base.py)"]

    JLink["JLinkDriver (drivers/jlink.py)"]
    PyOCD["PyOcdDriver (drivers/pyocd_driver.py)"]
    OpenOCD["OpenOcdDriver (drivers/openocd.py)"]
    Sim["VirtualTargetBench (drivers/simulator.py)"]

    Subproc["SubprocessCommandRunner (OS 进程边界)"]
    SDKs["pylink DLL / pyOCD Python SDK (硬件库边界)"]

    UI <-->|"REST + WebSocket"| API
    API --> Profiles
    API --> Engine
    API --> Registry
    API --> Sim

    Engine --> Registry
    Engine --> Base
    Engine --> Models
    Registry --> Base
    Registry --> Models

    JLink -.->|"实现"| Base
    PyOCD -.->|"实现"| Base
    OpenOCD -.->|"实现"| Base
    Sim -.->|"代理包装"| Base

    JLink --> Subproc
    JLink --> SDKs
    PyOCD --> Subproc
    PyOCD --> SDKs
    OpenOCD --> Subproc
```

---

## 3. 各模块职责矩阵

| 模块路径 | 核心职责 | 对外暴露接口（Interface） | 隐藏的内部复杂度（Implementation） |
| :--- | :--- | :--- | :--- |
| `src/probe_auto_dload/models.py` | 公共配置与多固件值对象定义与校验 | `CommonConfig`, `FirmwareImage`, `FlashJobConfig`, `TransportProtocol`, `EraseMode` | 十六进制/十进制地址解析、`.bin` 地址必填约束、启用固件过滤、速率与防抖边界检查 |
| `src/probe_auto_dload/drivers/base.py` | 探针驱动统一契约与系统进程端口 | `ProbeDriver`, `ConfigFieldSpec`, `TargetPresence`, `FlashExecutionResult`, `CommandRunner` | 子进程编码兼容（UTF-8 容错）、超时强杀与异常归一化 |
| `src/probe_auto_dload/registry.py` | 驱动注册发现与动态专属参数校验 | `DriverRegistry.register()`, `list_descriptors()`, `resolve_and_validate_job()` | 按驱动声明的 `ConfigFieldSpec` 自动完成默认值填充、布尔/数值类型强转、下拉枚举与范围校验 |
| `src/probe_auto_dload/drivers/jlink.py` | SEGGER J-Link 探测与多固件烧录 | `JLinkDriver` (`probe_target`, `erase_and_flash`, `config_schema`) | `pylink` DLL 与 `JLink.exe -NoGui 1 -ExitOnError 1` 自动切换、短会话句柄防缓存、5V 供电与临时脚本清理 |
| `src/probe_auto_dload/drivers/pyocd_driver.py` | pyOCD 探测与多固件单事务烧录 | `PyOcdDriver` | `kHz -> Hz` 频率换算、非阻塞探针枚举（`-W` / `blocking=False`）、多文件 `FileProgrammer` 合并提交、`.pack` 校验 |
| `src/probe_auto_dload/drivers/openocd.py` | OpenOCD 探测与 Tcl 脚本烧录 | `OpenOcdDriver`, `infer_openocd_target_cfg()` | 20+ 主流 MCU 家族 `target/*.cfg` 自动推导、多 Flash Bank 遍历全擦、Windows 路径正斜杠花括号 `{...}` 转义 |
| `src/probe_auto_dload/engine.py` | 连续批量自动识别、烧录与断开循环 | `BatchAutoFlashEngine` (`start`, `stop`, `step_once`, `snapshot`, `subscribe`) | 后台守护线程管理、无锁阻塞硬件调用、接入/断开双向防抖、单板防重刷闭环、有界环形日志与历史队列 |
| `src/probe_auto_dload/web/app.py` | HTTP 控制面、本地文件浏览与实时推送 | `create_app()` | 跨线程 `call_soon_threadsafe` WebSocket 广播、固件上传暂存、受控本地目录树浏览 |

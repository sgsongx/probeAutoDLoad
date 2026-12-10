# TDD 测试策略与问题排查修复报告

## 1. TDD 预定义测试缝隙（Seams）总览

本项目严格按照“先写失败测试（Red）➔ 编写最小完备实现（Green）➔ 独立接口回归”的垂直切片 TDD 流程构建，全部测试均针对公共接口（Public Seam）编写，仅在操作系统子进程与第三方硬件 SDK 边界注入替身。

| 缝隙编号 | 测试文件 | 被测公共接口 | 捕获的缺陷类型 |
| :--- | :--- | :--- | :--- |
| **Seam 1** | `tests/test_models_and_validation.py` | `CommonConfig`, `FirmwareImage`, `FlashJobConfig` | `.bin` 缺失起始地址、非法十六进制地址、固件文件不存在、全部固件被禁用、非法协议/速率/擦除方式、防抖计数越界 |
| **Seam 2** | `tests/test_driver_registry.py` | `DriverRegistry`, `ProbeDriver` | 新增第三方驱动无侵入注册、驱动专属 Schema 导出、默认值自动填充、布尔/数字类型强转、必填项与枚举范围拒绝、协议兼容性拦截 |
| **Seam 3a** | `tests/test_jlink_driver.py` | `JLinkDriver` | `pylink` DLL 与 `JLink.exe` 双后端切换、每次探测后强制 `close()` 防止句柄缓存、5V 供电指令、多固件（`.bin` + `.hex`）顺序加载与校验复位 |
| **Seam 3b** | `tests/test_pyocd_driver.py` | `PyOcdDriver` | `kHz -> Hz` 换算、`-W` / `blocking=False` 非阻塞连接、`.pack` 路径校验、多固件单事务 `add_file + commit` 与 CLI `file.bin@0x08000000` 语法 |
| **Seam 3c** | `tests/test_openocd_driver.py` | `OpenOcdDriver` | MCU 型号自动推导 `target/*.cfg`、Windows 含反斜杠与空格路径的 `{E:/...}` Tcl 安全引用、多 Bank 遍历全擦与扇区按需擦写切换 |
| **Seam 4** | `tests/test_batch_engine.py` | `BatchAutoFlashEngine` | 完整“等待接入 ➔ 擦写 ➔ 等待断开 ➔ 下一片接入”循环、同板未断开绝不重复刷写、单周期接触抖动过滤、单板失败隔离与工具缺失致命错误中止 |
| **Seam 5** | `tests/test_web_api_and_ws.py` & `tests/test_real_toolchains_and_edge_cases.py` | `create_app()`, `SubprocessCommandRunner`, `cli_main()` | REST 422 字段级错误定位、多固件上传、预设增删改查、WebSocket 实时状态流、重复启动 409 冲突保护、真实子进程超时与命令缺失处理 |

### 测试覆盖率实测结果

在 Python 3.12（含 `pylink-square 1.7.0`、`pyocd 0.45.1`）与 Python 3.14 双环境下执行 **32 项自动化测试全部通过（100% Pass）**，总体语句覆盖率 **86%**（核心抽象层 `drivers/base.py` 100%、`profiles.py` 94%、`engine.py` 91%、`web/app.py` 90%），Ruff 静态代码检查 **0 告警**。

---

## 2. 开发与实测过程中的问题排查与修复记录

### 问题 1：pyOCD 多固件共享 Flash 扇区二次擦除覆盖隐患
- **排查发现**：在审阅 `pyocd.flash.file_programmer.FileProgrammer` 源码时发现，若在循环中对多个固件依次调用 `programmer.program(path)`，当两个 `.bin` 固件（例如 `0x08000000` 处的 Bootloader 与 `0x08003800` 处的配置块）落在同一个 16KB 物理扇区时，第二次调用 `program()` 的扇区擦除会把第一个固件擦空。
- **修复方案**：在 `PyOcdDriver` 的 Python SDK 后端中统一使用单个 `FileProgrammer` 实例对所有启用固件依次调用 `add_file()`，最后执行一次 `commit()` 由底层 `FlashBuilder` 在内存中合并同扇区数据后再一次性擦写；在 CLI 后端中同样将全部 `file@addr` 参数合并至单次 `pyocd load` 命令执行。

### 问题 2：J-Link `JLINKARM_IsConnected()` 缓存导致拔出芯片后无法识别断开
- **排查发现**：`pylink.JLink.target_connected()` 底层依赖连接标志位，若复用已打开并连接过的 `JLink` 实例，物理拔掉目标板后仍可能返回 `True`，导致状态机卡死在 `WAITING_DISCONNECT`；此外 `JLink.exe` 在型号拼写不匹配时默认会弹出 Windows 图形选择框挂起进程。
- **修复方案**：`JLinkDriver` 在每次探测与烧录周期均通过 `try ... finally: handle.close()` 维护干净的短会话生命周期；CLI 后端统一强制附加 `-NoGui 1 -ExitOnError 1` 参数杜绝弹窗挂起。

### 问题 3：OpenOCD 在 Windows 下遇到含空格或反斜杠固件路径时 Tcl 转义失败
- **排查发现**：OpenOCD `-c` 参数采用 Tcl 语法解析，Windows 路径如 `E:\Studying\test app\boot.bin` 中的 `\t`、`\b` 会被 Tcl 当作制表符与退格转义符，空格则会截断参数。
- **修复方案**：实现 `_tcl_brace_path()` 将路径统一规范化为 POSIX 正斜杠格式并包裹在 Tcl 花括号字面量 `{E:/Studying/test app/boot.bin}` 中，并通过含空格目录名（`build output/boot loader.bin`）的专门单元测试锁定该行为。

### 问题 4：跨 Python 环境运行 `pytest` 时 `tests` 命名空间包冲突
- **排查发现**：在 Python 3.14 环境（全局 `site-packages` 中存在第三方库误打包的顶层 `tests` 包）下运行测试时，无 `__init__.py` 的本地 `tests/` 目录作为 PEP 420 命名空间包优先级低于常规包，导致 `from tests.xxx import ...` 抛出 `ModuleNotFoundError`。
- **修复方案**：解除测试文件之间的跨模块导入耦合，将各测试文件的边界替身保持独立自包含，并在 `pyproject.toml` 中显式配置 `pythonpath = ["src", "."]`，确保任意 Python 环境与任意 `pytest` 启动方式均稳定通过。

### 问题 5：真实浏览器 E2E 截图审视发现的 6 项 UI 排版与文案缺陷
- **现象重现**：启动本地服务并在 `1440x920` 视口下执行三块板卡（成功 + 故障注入 + 成功）实测截图后发现：
  1. 顶部预设 `<select>` 与 J-Link `执行后端` `<select>` 在长文本选项下发生换行并与下方辅助说明贴靠；
  2. 批次记录表中 `序号` 表头与 `成功`/`失败` 状态徽章发生纵向折行（`成`/`功`）；
  3. 状态灯塔右上角 `Target: SIM-MCU-003` 徽章折成两行且混用英文前缀；
  4. 多固件表格中 `固件本地路径` 列偏窄，地址占位符略微裁切；
  5. `.bin` 缺少地址时的错误横幅带有底层英文 `[address] Binary firmware...` 前缀；
  6. `1440x920` 首屏底部实时终端日志仅露出 2 行。
- **修复与回归确认**：
  - 为 `select.control-input` 增加单行省略与内边距规范，加宽预设选择器并精简下拉选项标题（详细解释归入下方 `help_text`）；
  - 为批次记录表头、关键列、状态徽章及目标 ID 徽章补充 `white-space: nowrap`；
  - 调整多固件表列宽比例并为路径输入框绑定完整路径悬停 `title`；
  - 为 `ConfigValidationError` 增加纯净中文 `user_message` 字段供前端横幅直接展示；
  - 收紧面板纵向间距与历史表最大高度，在 `1440x920` 首屏可直接展示 11+ 行实时探针日志。二次浏览器硬刷新回归截图验证全部 6 项问题彻底消除，并在 `820x920` 窄屏视口下验证单列响应式布局零横向溢出。

### 问题 6：Windows 下启动报 `[Errno 13] ... [winerror 10013] 以一种访问权限不允许的方式做了一个访问套接字的尝试`
- **根因定位**：通过 `netsh interface ipv4 show excludedportrange protocol=tcp` 排查确认，Windows Hyper-V / WSL2 / WinNAT 服务在开机时动态保留了 `8081..8780` 连续 700 个 TCP 端口排除段。任何进程尝试 `bind(('127.0.0.1', 8763))` 或 `8765` 均会被 Windows 内核网络栈以 `WSAEACCES`（`WinError 10013`）拒绝；此外旧版入口在确认端口绑定成功前便启动浏览器弹窗线程，会导致绑定失败时弹出无效页面。
- **修复方案**：
  1. 在 `src/probe_auto_dload/__main__.py` 中新增 `bind_server_socket()`：Windows 下采用 `SO_EXCLUSIVEADDRUSE` 预先真实绑定监听套接字并直接移交 `uvicorn.Server.run(sockets=[sock])`（彻底消除端口探测与服务启动之间的竞态窗口）；
  2. 将默认首选端口调整至避开 WinNAT 高频低位保留区的 `18765`，并在遇到 `WinError 10013`（系统保留）或 `WinError 10048`（端口占用）时自动扫描顺延至下一个可用端口（如 `8763 -> 8781`），同时支持 `--port 0` 系统随机分配与 `--strict-port` 严格失败模式；
  3. 仅在 `server.started` 就绪后才使用实际绑定成功的端口打开桌面工作台窗口。

### 问题 7：J-Link 识别到 STM32F103ZE 芯片后烧录 `.hex` 报失败（`OnDisconnectTarget() end` / `ERROR: Unknown command`）
- **硬件实测复现**：针对已接入的 `Segger J-Link PLUS (V7.98a)` + `STM32F103ZE`（`SW-DP ID 0x1BA01477`）+ `D:\LED.hex` 复现探针完整输出日志，定位到三处叠加问题：
  1. **直接根因（无效的 J-Link 校验开关指令）**：开启“烧录后校验 Flash”时，旧版脚本发送了 `exec EnableFlashDLVerify = 1`，J-Link V7.98a 返回 `ERROR: Unknown command`；虽然随后的 `loadfile` 实际已完成 Flash 比对写入与复位运行（返回码 `0`），但输出中的 `ERROR:` 触发了驱动的错误关键字判定，导致整次烧录被判为失败。
  2. **错误摘要提取偏差**：失败时旧版提取了标准输出的最后一行（`OnDisconnectTarget() end - Took 632us`），掩盖了前面真正的 `ERROR:` 行。
  3. **`.hex` / `.elf` 内嵌地址与首行默认起始地址冲突**：UI 首行默认填有 `0x08000000`，选择 `D:\LED.hex` 后未自动清空该地址，导致向仅对 `.bin` 接受地址参数的 `LoadFile <FileName>, [<Addr> (.bin only)]`（及 OpenOCD `flash write_image` 偏移参数）多传了 `0x08000000`。
- **修复与实板验证**：
  1. 在 `src/probe_auto_dload/drivers/jlink.py` 中将校验配置修正为 J-Link V7.98a 官方支持的 `exec SetVerifyDownload = 1` / `0`；
  2. 改进 `_extract_jlink_error_line()` 精确提取包含错误关键字的故障行，并在探测切换到烧录之间增加 USB 句柄释放缓冲与瞬时通信超时重试；
  3. 在 J-Link、OpenOCD 驱动以及前端固件表格（`app.js`）中对 `.hex` / `.elf` 等自带内嵌地址的格式自动忽略并清空起始地址输入框；
  4. 连接实板 `STM32F103ZE` 实测 `D:\LED.hex` 烧录：0.36s 完成连接、校验下载与复位运行（`O.K.`，零报错）。

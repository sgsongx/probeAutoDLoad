# ProbeAutoDLoad

嵌入式微控制器（MCU）批量自动识别接入与多固件烧录上位机系统，原生支持 **SEGGER J-Link**、**pyOCD** 与 **OpenOCD** 三大调试生态，专为实验室与产线烧录治具（Pogo-Pin）连续自动作业设计。

## 核心特性

1. **三大调试器驱动开箱支持，极易横向扩展**
   - **SEGGER J-Link**：同时支持 `pylink-square` 原生 DLL SDK 与 `JLink.exe` Commander 脚本两种执行后端，支持探针序列号绑定、远程 IP、5V 目标供电（Pin 19）、回读校验与自动复位运行。
   - **pyOCD**：同时支持 `pyocd` Python SDK（采用单事务 `FileProgrammer.add_file` + `commit()`，避免多固件共享扇区互相擦除）与 `pyocd` CLI 命令行后端，支持 CMSIS-Pack（`.pack`）加载、连接复位策略（`under-reset` / `halt` 等）、Smart Flash 与快速 CRC 校验。
   - **OpenOCD**：支持接口脚本（CMSIS-DAP / ST-Link / J-Link / FTDI 等）与目标芯片脚本（常见 STM32 / GD32 / nRF52 / RP2040 型号可自动推导），内置多 Flash Bank 全擦循环及 Windows 含空格路径的 Tcl 花括号安全转义。
   - **声明式驱动扩展架构**：驱动通过 `ConfigFieldSpec` 自描述其专属参数模式（Schema），新增驱动无需修改核心引擎或前端界面代码。
2. **完整的公共与多固件映射配置**
   - 统一配置待烧录 MCU 型号、传输协议（`SWD` / `JTAG`）、时钟速率（kHz）及 Flash 擦除方式（`sector` / `chip` / `mass` / `none`）。
   - 支持同时配置并按序烧录**多个固件**（支持 `.bin` / `.hex` / `.elf` / `.axf` / `.s37` / `.s19` / `.srec` / `.mot` 等格式，如 `Bootloader.bin` @ `0x08000000` + `App.s37`），内置 `.bin` 起始地址强制校验、pyOCD S-Record 自动转换、本机磁盘目录浏览与文件上传导入、板卡配置预设方案保存/切换。
3. **全自动闭环批量烧录状态机**
   - 点击**开始自动烧录**后自动循环执行：**防抖识别 MCU 接入 ➔ Flash 擦除 ➔ 多固件写入与校验 ➔ 等待当前 MCU 物理断开（防重复刷写）➔ 自动归位等待下一颗 MCU 接入**。
   - 内置**靶机仿真联调模式**，无需连接物理硬件即可在界面上演练完整的接入、烧录、故障注入与断开恢复全流程。

---

## 目录架构

```text
probeAutoDLoad/
├── 需求说明.md                         # 原始系统需求说明
├── README.md                          # 项目快速上手与导航说明
├── GLOSSARY.md                        # 领域统一语言术语表
├── pyproject.toml                     # 包构建、依赖与 pytest/ruff 配置
├── docs/
│   ├── architecture.md                # 系统分层架构与深模块耦合设计文档
│   ├── state-machine.md               # 批量自动识别与烧录状态机设计说明
│   ├── driver-extension-guide.md      # 新调试探针驱动开发与接入指南
│   ├── api-and-ui-design.md           # REST/WebSocket 接口契约与工业工作台 UI 设计
│   ├── test-and-troubleshooting.md    # TDD 测试缝隙设计、问题排查与修复记录
│   └── adr/
│       ├── 0001-schema-driven-probe-driver-seam.md
│       └── 0002-local-web-workbench-architecture.md
├── src/
│   └── probe_auto_dload/
│       ├── __init__.py
│       ├── __main__.py                # 命令行启动入口 (python -m probe_auto_dload)
│       ├── models.py                  # 核心领域值对象与参数校验规则
│       ├── registry.py                # 声明式驱动注册表与动态 Schema 校验器
│       ├── engine.py                  # 批量自动识别/擦写/等待断开核心状态机引擎
│       ├── profiles.py                # 板卡烧录预设方案 JSON 持久化
│       ├── drivers/
│       │   ├── base.py                # ProbeDriver 抽象契约、字段模式与进程边界端口
│       │   ├── jlink.py               # SEGGER J-Link 驱动实现
│       │   ├── pyocd_driver.py        # pyOCD 驱动实现
│       │   ├── openocd.py             # OpenOCD 驱动实现
│       │   └── simulator.py           # 虚拟靶机联调仿真代理
│       └── web/
│           ├── app.py                 # FastAPI REST / 本地文件浏览 / WebSocket 推送服务
│           └── static/                # 工业仪器风格上位机前端 (index.html, styles.css, app.js)
└── tests/
    ├── test_models_and_validation.py  # 缝隙 1：公共配置与多固件模型单元测试
    ├── test_driver_registry.py        # 缝隙 2：驱动注册表与动态 Schema 校验测试
    ├── test_jlink_driver.py           # 缝隙 3a：J-Link 双后端驱动测试
    ├── test_pyocd_driver.py           # 缝隙 3b：pyOCD 双后端与多固件单事务测试
    ├── test_openocd_driver.py         # 缝隙 3c：OpenOCD 路径转义与多 Bank 擦写测试
    ├── test_batch_engine.py           # 缝隙 4：批量自动循环与防抖状态机测试
    ├── test_web_api_and_ws.py         # 缝隙 5：Web API 与 WebSocket 端到端测试
    └── test_real_toolchains_and_edge_cases.py # 进程边界、异常路径与 CLI 集成测试
```

---

## 快速安装与启动

### 1. 安装依赖

```powershell
# 开发模式安装核心依赖与测试套件
pip install -e ".[dev]"

# 可选安装原生 Python 探针 SDK（未安装时各驱动亦可直接调用本机 JLink.exe / pyocd / openocd 可执行程序）
pip install -e ".[jlink,pyocd]"
```

### 2. 启动上位机工作台

```powershell
# 默认优先绑定 127.0.0.1:18765（若遇端口占用或 Windows Hyper-V/WinNAT 端口保留会自动顺延切换可用端口），并自动以独立桌面窗口 (--app) 打开工作台
python -m probe_auto_dload

# 自定义端口或仅启动后台服务（加 --strict-port 可禁用端口自动顺延）
python -m probe_auto_dload --host 127.0.0.1 --port 18765 --no-browser
```

启动后在浏览器或自动弹出的独立桌面窗口中访问控制台打印的监听地址（默认 `http://127.0.0.1:18765`）。

### 3. 运行测试与代码质量检查

```powershell
pytest --cov=probe_auto_dload --cov-report=term-missing
ruff check src tests
```

---

## 设计文档索引

- [领域术语表 (GLOSSARY.md)](./GLOSSARY.md)
- [系统分层架构设计 (docs/architecture.md)](./docs/architecture.md)
- [批量烧录状态机规范 (docs/state-machine.md)](./docs/state-machine.md)
- [探针驱动扩展开发指南 (docs/driver-extension-guide.md)](./docs/driver-extension-guide.md)
- [API 契约与工业工作台 UI 设计 (docs/api-and-ui-design.md)](./docs/api-and-ui-design.md)
- [TDD 测试策略与问题排查修复报告 (docs/test-and-troubleshooting.md)](./docs/test-and-troubleshooting.md)
- [架构决策记录 0001：Schema 驱动的探针缝隙 (docs/adr/0001-schema-driven-probe-driver-seam.md)](./docs/adr/0001-schema-driven-probe-driver-seam.md)
- [架构决策记录 0002：基于核心引擎的本地 Web 工作台 (docs/adr/0002-local-web-workbench-architecture.md)](./docs/adr/0002-local-web-workbench-architecture.md)

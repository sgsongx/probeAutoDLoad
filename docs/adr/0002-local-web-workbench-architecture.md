# 0002: Local Web Workbench over Core Engine

上位机采用“纯 Python 核心领域引擎 + FastAPI 本地服务（REST + WebSocket） + 浏览器工业工作台 UI（支持 Edge/Chrome `--app` 独立桌面窗口模式启动）”的分层架构，而非直接将业务逻辑耦合在 PyQt/Tkinter 控件回调中。该设计使核心引擎与驱动层零 UI 依赖，同时无需在不同 Python 环境中额外编译安装重量级原生 GUI 库即可跨环境开箱运行，并支持通过 HTTP/WebSocket 与真实浏览器自动化完成端到端回归验证。

## Considered Options

- **PyQt6 / PySide6 原生桌面界面**：在部分未预装 Qt 绑定的 Python 环境中无法直接运行，且无头自动化测试与跨线程信号槽调试成本较高。
- **Tkinter 原生界面**：标准库自带，但多固件动态表格、驱动 Schema 动态表单及工业状态灯塔的视觉表达力与交互体验较弱。

## Consequences

- 浏览器安全沙箱默认隐藏 `<input type="file">` 的本地绝对路径；因此本地服务端专门提供仅绑定 `127.0.0.1` 的受控本地文件浏览接口（`/api/fs/list`）与固件上传暂存接口（`/api/firmwares/upload`），同时支持直接粘贴本地路径。

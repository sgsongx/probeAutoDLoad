# 0001: Schema-Driven Probe Driver Seam

我们将每个调试生态（J-Link、pyOCD、OpenOCD 及未来扩展驱动）建模为自描述的 `ProbeDriver` 模块：驱动不仅实现统一的 `probe_target()`（目标在位探测）与 `erase_and_flash()`（Flash 擦除与多固件烧录）接口，还通过声明式 `ConfigFieldSpec` 列表暴露其驱动专属配置模式（Schema）。这样新增第四种驱动（如 `stlink-cli` 或 `esptool`）时，仅需实现驱动类并注册到 `DriverRegistry`，校验层、REST 接口与前端 UI 会自动渲染该驱动的专属表单并完成校验，无需修改引擎或前端代码。

## Considered Options

- **前端硬编码各驱动配置表单**：为 J-Link、pyOCD、OpenOCD 在 UI 和路由层分别编写固定字段。放弃原因：每次扩展新驱动都必须跨后端模型、API、前端 HTML/JS 散弹式修改（Shotgun Surgery），违背高内聚低耦合与易扩展要求。
- **无结构化校验的自由字典/命令行字符串**：仅提供一个文本框让用户手填驱动参数。放弃原因：易出错且用户体验差，无法为不同驱动提供路径选择、布尔开关、枚举下拉及字段级错误提示。

## Consequences

- `DriverRegistry` 统一承担驱动专属配置的默认值填充、类型转换与必填/枚举/数值范围校验。
- 每次 `probe_target()` 调用保持无状态或短会话语义，确保探针在目标板热插拔（接入与断开检测）时不会因底层句柄缓存而误判在位状态。

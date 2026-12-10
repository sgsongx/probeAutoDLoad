# API 契约与工业工作台 UI 设计说明

## 1. REST 与 WebSocket 接口契约

上位机后端基于 FastAPI 构建，默认仅绑定本机回环地址 `127.0.0.1:18765`（遇到端口被占用或被系统保留时自动顺延至下一个可用端口）。

### 1.1 REST 接口一览

| 方法与路径 | 用途 | 请求体 / 查询参数 | 响应结构摘要 |
| :--- | :--- | :--- | :--- |
| `GET /api/drivers` | 获取全部已注册驱动元数据、动态配置 Schema、本机工具链检出情况及上次配置草稿 | 无 | `{drivers: [...], detected_tools: {...}, last_draft: {...}}` |
| `GET /api/session` | 查询当前批量烧录引擎快照与仿真靶机状态 | 无 | `{snapshot: {...}, simulation: {...}}` |
| `POST /api/session/validate` | 预校验公共配置与驱动专属配置 | `FlashJobConfig` JSON | `200 {valid: true, job: {...}}` 或 `422 {detail, user_message, field}` |
| `POST /api/session/start` | 校验参数并启动自动识别烧录会话 | `{job: {...}, simulation: bool}` | `200 {snapshot, simulation, job}`；运行中重复启动返回 `409` |
| `POST /api/session/stop` | 安全停止当前批量会话 | 无 | `200 {snapshot, simulation}` |
| `POST /api/session/reset-stats` | 清零批次成功/失败计数、历史记录与日志缓存 | 无 | `200 {snapshot, simulation}` |
| `POST /api/firmwares/upload` | 上传固件镜像至本地受管工作区并返回绝对路径 | `multipart/form-data` (`file`) | `{filename, path, size, format, requires_address}` |
| `GET /api/fs/list` | 浏览本机磁盘分区与目录文件（解决浏览器隐藏真实本地路径问题） | `?path=<目录路径>`（留空列出磁盘分区） | `{current_path, parent_path, entries: [{name, path, is_dir, size}]}` |
| `GET /api/profiles` | 获取已保存的板卡烧录预设列表 | 无 | `{profiles: [{name, updated_at, job}]}` |
| `POST /api/profiles` | 保存或更新板卡烧录预设 | `{name: str, job: {...}}` | `{profile: {...}}` |
| `DELETE /api/profiles/{name}` | 删除指定预设方案 | URL 路径参数 `name` | `{deleted: bool}` |
| `POST /api/simulation/target` | 控制虚拟靶机接入、断开及故障注入 | `{action: "connect"\|"disconnect"\|"fault_on"\|"fault_off"}` | `{simulation: {...}}` |

### 1.2 WebSocket 实时事件流 (`WS /ws/events`)

连接建立后服务端立即推送一帧初始化全量快照，随后在每次状态跃迁或探针输出日志时实时推送：

- **`init`**：`{type: "init", snapshot: {...}, simulation: {...}}`
- **`state_changed`**：`{type: "state_changed", snapshot: {...}}`
- **`log`**：`{type: "log", entry: {time: "22:38:19.137", level: "info"|"driver"|"success"|"error", message: "..."}}`
- **`simulation_changed`**：`{type: "simulation_changed", simulation: {...}}`

---

## 2. 工业仪器工作台 UI 设计体系

UI 遵循台式硬件测试仪器（Rohde & Schwarz / Keysight 明亮实验室面板与产线工位安灯系统）的视觉语境进行专项设计：

### 2.1 色彩令牌（6 项核心基础色值）

| 令牌名 | 色值 | 角色定义 |
| :--- | :--- | :--- |
| `--bench-chassis` | `#E2E8F0` | 阳极氧化铝仪器机箱底色 |
| `--faceplate` | `#F7F9FC` | 仪器面板工作区浅色基底（与正文墨色对比度 > 14:1） |
| `--bezel-rule` | `#C1CDDB` | 1px/2px 精密机械分隔线（取代通用浮空圆角阴影卡片） |
| `--technical-ink` | `#131E29` | 高对比度工程主文本墨色 |
| `--probe-cobalt` | `#0A58A3` | 主操作按钮及“等待 MCU 接入”监听态主色 |
| `--solder-amber` | `#B86B00` | “正在擦除与写入”作业态警示色（配合 `#0F7B43` 信号翠绿成功态与 `#B42318` 故障绯红失败态） |

### 2.2 布局与排版纪律

- **不对称双栏机架布局**：左侧为**配置机架**（公共参数 + 多固件映射表 + 驱动专属动态表单，运行时自动置灰锁定防误触）；右侧为**产线监控台**（顶部巨幅**工位状态灯塔** + 4 阶段物理流水指示器 + 良率统计表 + 批次历史台账 + 实时探针终端）。
- **唯一视觉重心**：将高饱和色块严格收敛在右上方的**工位状态灯塔（Operator Beacon）**，便于操作员手持探针治具在半米外余光即可辨认“等待接入 / 正在烧录 / 成功请移开 / 失败请排查”。
- **等宽对齐**：所有内存地址（`0x08000000`）、时钟频率（`4000 kHz`）、耗时（`0.56s`）与计数器统一采用等宽字体并启用 `tabular-nums` 数字等宽对齐。
- **响应式与无障碍**：全控件配备 `2px solid #0A58A3` 键盘 `:focus-visible` 焦点环；支持 `prefers-reduced-motion: reduce` 动效降级；窄屏（`<= 1080px`）自动将工位监控台置顶单列堆叠，零横向滚动溢出。

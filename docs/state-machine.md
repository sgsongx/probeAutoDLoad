# 批量自动识别与烧录状态机规范

## 1. 设计背景

在批量产线或实验室治具烧录场景中，操作员手持弹簧探针（Pogo-Pin）或插拔排线依次接触多块电路板。系统必须满足三项关键物理约束：

1. **接触防抖（Debounce）**：探针刚接触焊盘瞬间可能出现毫秒级通断抖动；未确认稳定连接前贸然开始擦除会导致芯片半擦写或通信超时。
2. **严禁同板重复刷写（Anti-Double-Flash）**：单块板卡烧录完成（无论成功或失败）后，操作员尚未移开探针期间，目标 MCU 依然在位；系统**必须等待当前 MCU 物理断开**后，才能重新进入下一块板卡的接入检测态。
3. **单板故障不中断整批会话（Fault Isolation）**：某块不良板卡烧录失败时，应准确计入失败统计并提示移开该不良板，断开后立即自动归位等待下一块正常板卡，无需人工重启上位机会话；仅当本机调试工具链缺失（如找不到 `openocd.exe`）时才进入致命错误态。

---

## 2. 状态转换图

```mermaid
stateDiagram-v2
    [*] --> IDLE

    IDLE --> WAITING_CONNECT : 点击“开始自动烧录” (参数校验通过)

    WAITING_CONNECT --> WAITING_CONNECT : probe_target() == False (重置接入计数)
    WAITING_CONNECT --> WAITING_CONNECT : probe_target() == True 且 连续次数 < connect_debounce_count
    WAITING_CONNECT --> FLASHING : 连续在位次数 >= connect_debounce_count

    FLASHING --> WAITING_DISCONNECT : erase_and_flash() 完成 (记录成功/失败结果与耗时)

    WAITING_DISCONNECT --> WAITING_DISCONNECT : probe_target() == True (当前板卡尚未移开，重置断开计数)
    WAITING_DISCONNECT --> WAITING_DISCONNECT : probe_target() == False 且 连续次数 < disconnect_debounce_count
    WAITING_DISCONNECT --> WAITING_CONNECT : 连续不在位次数 >= disconnect_debounce_count (自动归位等待下一片)

    WAITING_CONNECT --> ERROR : DriverExecutionError (工具链可执行文件缺失等致命错误)
    FLASHING --> ERROR : DriverExecutionError
    WAITING_DISCONNECT --> ERROR : DriverExecutionError

    WAITING_CONNECT --> IDLE : 点击“停止自动烧录”
    FLASHING --> IDLE : 点击“停止自动烧录” (当前原子指令结束后安全退出)
    WAITING_DISCONNECT --> IDLE : 点击“停止自动烧录”
    ERROR --> IDLE : 点击“停止自动烧录”
```

---

## 3. 各阶段行为与工位灯塔反馈

| 状态枚举 (`SessionPhase`) | 物理含义 | 工位状态灯塔颜色与指令 | 配置区锁定状态 |
| :--- | :--- | :--- | :--- |
| `idle` | 会话未启动或已手动停止 | 石墨灰：`空闲待命，配置参数后点击“开始自动烧录”` | 可编辑 |
| `waiting_connect` | 探针周期性轮询总线，等待新 MCU 接入 | 精密钴蓝（呼吸指示灯）：`等待目标 MCU 接入...` | 锁定只读 |
| `flashing` | 已确认 MCU 稳定在位，正在执行擦除与多固件顺序写入 | 琥珀橙：`第 #N 片 MCU 已识别接入，正在执行 Flash 擦除与多固件更新...` | 锁定只读 |
| `waiting_disconnect` (`last_cycle_outcome="pass"`) | 本片全部固件写入并校验成功，等待操作员移开当前板卡 | 信号翠绿：`第 #N 片烧录成功 — 请断开当前 MCU` | 锁定只读 |
| `waiting_disconnect` (`last_cycle_outcome="fail"`) | 本片擦写或校验失败，等待操作员移开不良板卡 | 故障绯红：`第 #N 片烧录失败：<原因> — 请断开当前 MCU` | 锁定只读 |
| `error` | 本机缺少所选驱动可执行文件等不可恢复配置错误 | 故障绯红：`驱动执行错误：<详情>` | 可点击停止后修改 |

---

## 4. 线程安全与资源边界保障

- **非阻塞状态快照**：`BatchAutoFlashEngine` 使用 `RLock` 仅保护内存态字段更新；耗时的硬件探测（`probe_target`）与固件擦写（`erase_and_flash`）均在锁外执行，确保 Web UI 查询 `/api/session` 或点击“停止”永不卡死。
- **即时唤醒停止**：轮询间隔采用 `threading.Event.wait(timeout=poll_interval_sec)` 实现，调用 `stop()` 时立即唤醒后台线程并在超时上限内安全汇合（`join`）。
- **有界内存占用**：实时日志采用容量为 `500` 条的环形队列（`deque(maxlen=500)`），批次历史采用容量为 `200` 条的环形队列，支持产线长时间（如通宵数千片）无人值守稳定运行。

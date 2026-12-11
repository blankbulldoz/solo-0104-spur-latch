# 岔栓 SpurLatch

岔栓为共享设备写入方签发独占字节区间票据。票据表示当前卷里的一段写权。接手方可以接走其中一段，原票立即失效，剩余部分取得新票。浏览器可固定提交版本检查历史占用，写入许可始终按现行卷核验。

## 运行

需要 Python 3.12 或更新的 POSIX 环境，无第三方依赖。Linux 本地卷和 macOS 本地工作目录均可使用。

```bash
python3 -m spurlatch --volume .spur-volume --port 8946
```

打开 `http://127.0.0.1:8946/`。示例先为设备域「斜轨」上的「折返」申请 `[0,128)`，期限填 `20`。点表格中的票据缩写可填入核验操作。固定视图后，把 `[32,96)` 交接给「北槽」，分别检查历史占用、旧票拒绝和新票许可。点「释放视图」恢复浏览现行占用。「刷段」和「压实」会启动后台任务。

服务默认只绑定回环地址，面向同一可信调用环境。设备域是逻辑标签，票据记录有完整读接口。接入生产设备时须由调用方控制能向服务发请求的主体，以及把许可判定和实际设备写入之间的时序纳入自己的安全契约。

## HTTP

接口均以 `/latch/v1` 为前缀。POST 发送 JSON 对象，维护和固定操作传 `{}`。请求体上限 64 KiB。标签由字母、数字、下划线、点或连字符组成，可使用中文，最长 48 字符。`start` 和 `end` 是半开区间整数端点。响应使用 JSON。

| 方法与路径 | 输入与结果 |
|---|---|
| POST `/obtain` | `arena, owner, start, end, until`。返回 `revision, grant`，冲突返回 409 和相交票据。 |
| POST `/transfer` | `ticket, owner, start, end`。返回 `revision, recipient, residuals`，源票撤销。 |
| POST `/renew` | `ticket, until`。期限必须延长，返回 `revision, grant`，票号不变。 |
| POST `/release` | `ticket`。返回 `revision, released`。 |
| POST `/clock` | `clock`。严格向前推进，返回 `revision, clock, expired`。 |
| POST `/permit` | `ticket, arena, start, end`。返回 `allowed, reason, revision, clock`，无状态变更。 |
| GET `/grants` | 可用 `arena` 和 `view` 查询活动票。返回 `revision, clock, grants`。 |
| POST `/pin`、`/unpin` | 固定返回 `view, revision`，释放接收 `{ "view": "…" }`。最多 64 张读视图。 |
| POST `/flush`、`/compact` | 返回 202 和任务标识。一次仅运行一个维护任务。 |
| GET `/jobs/{id}` | 查询维护阶段和结果，保留最近 64 条。 |
| GET `/status`、`/ready` | 查看版本、水位、段、重开报告与写入就绪。卷停止写入时 `/ready` 返回 503。 |

逻辑时钟范围为 `0…2⁵³−1`。登记的票据期限严格晚于卷时钟时为活动状态。已确认回执的提交跨重开持久化。若确认尚未收到，完整落盘的提交可能存在，重开后按所见卷状态判定。写入许可与读取时钟都由同一次内部读决定。目录需要支持文件锁、`fsync` 和同目录原子替换。隔离复演用临时目录。

## 验证

```bash
python3 -m compileall -q spurlatch examples
python3 examples/walkthrough.py handoff
python3 examples/walkthrough.py compact
python3 examples/walkthrough.py concurrent --contrast
python3 examples/walkthrough.py truncation
python3 examples/walkthrough.py refusal
# 恢复验收组：4 不可变段/128 活动票同种子，覆盖正常重开、WAL 短尾、
# 完整失序事务三现场，实测 2 s 就绪/拒绝与 96 MiB 峰值 RSS 闸门
python3 tests/recovery_acceptance.py
# 或 bash tests/run_acceptance.sh；详见 tests/README.md
```

`python3 examples/walkthrough.py --help` 列出可独立复演的生产流程。重开示例会启动和结束自己的进程，只操作自动创建的临时卷。`recovery` 验证无损退出后重放，`truncation` 加入不完整尾帧，`refusal` 移走临时卷里一个被引用的段。`tests/recovery_acceptance.py` 是独立的自动复跑恢复验收：每个现场在独立 Linux 卷（默认 `/dev/shm` tmpfs，可用 `--volume-root` 指向专用卷）上启动真实 HTTP 子进程，在 SIGKILL 前落盘确认回执，分别判定旧票拒绝与接手票可写、中断前复核固定视图、短尾只截断一次且二次重开不再截断、完整失序事务退出码 2 拒绝就绪，并实际计量启动时延与峰值 RSS，失约即以非零码失败；证据与机器可读报告写入运行目录的 `report.json`。

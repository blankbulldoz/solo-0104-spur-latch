# 岔栓 SpurLatch

岔栓为共享设备写入方签发独占字节区间票据。票据表示当前卷里的一段写权。接手方可以接走其中一段，原票立即失效，剩余部分取得新票。浏览器可固定提交版本检查历史占用，写入许可始终按现行卷核验。

## 运行

需要 Python 3.12 或更新的 POSIX 环境，无第三方依赖。Linux 本地卷和 macOS 本地工作目录均可使用。

```bash
python3 -m spurlatch --volume .spur-volume --port 8946
```

打开 `http://127.0.0.1:8946/`。示例先为设备域「斜轨」上的「折返」申请 `[0,128)`，期限填 `20`。点表格中的票据缩写可填入核验操作。核验方式选「最大可写前缀」时，对 `[64,129)` 会显示可推进到 128 及相邻 `[128,192)` 持票人的停止原因；保持「整段核验」则仍是原来的全有或全无结果。固定视图后，把 `[32,96)` 交接给「北槽」，分别检查历史占用、旧票拒绝和新票许可。点「释放视图」恢复浏览现行占用。「刷段」和「压实」会启动后台任务。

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
| POST `/permit` | `ticket, arena, start, end`，可选 `mode`（缺省 `full`；`prefix` 为最大可写前缀）或布尔 `prefix`。整段模式仍只返回 `allowed, reason, revision, clock`，无状态变更。前缀模式额外返回 `prefix{start,end,length}`、`advance_to`、`writable_bytes`、`complete`、`prefix_allowed` 与结构化 `stop_reason`。 |
| POST `/permit/recheck` | `ticket, arena, start, end, revision`，可选 `clock, mode`。用许可响应自带的卷版本（和时钟）重算同一裁决，只读；时钟与该版本不符返回 409 `clock_mismatch`。 |
| GET `/grants` | 可用 `arena` 和 `view` 查询活动票。返回 `revision, clock, grants`。 |
| POST `/pin`、`/unpin` | 固定返回 `view, revision`，释放接收 `{ "view": "…" }`。最多 64 张读视图。 |
| POST `/flush`、`/compact` | 返回 202 和任务标识。一次仅运行一个维护任务。 |
| GET `/jobs/{id}` | 查询维护阶段和结果，保留最近 64 条。 |
| GET `/status`、`/ready` | 查看版本、水位、段、重开报告与写入就绪。卷停止写入时 `/ready` 返回 503。 |

逻辑时钟范围为 `0…2⁵³−1`。登记的票据期限严格晚于卷时钟时为活动状态。已确认回执的提交跨重开持久化。若确认尚未收到，完整落盘的提交可能存在，重开后按所见卷状态判定。写入许可与读取时钟都由同一次内部读决定。目录需要支持文件锁、`fsync` 和同目录原子替换。隔离复演用临时目录。

## 前缀核验

设备驱动一次写一个连续范围；当请求只比票据多碰相邻区间的一个字节时，整段核验只会给出 `outside_ticket`。`POST /permit` 的 `mode:"prefix"`（或 `"prefix":true`）改返回**从请求起点开始、本票在当前卷快照下可覆盖的最长前缀**：

- `prefix = [start, end)` 与 `advance_to = end` 是驱动可以先推进到的终点，`writable_bytes` 是前缀字节数；`complete` 表示请求整段落在票内，`prefix_allowed` 表示从原起点存在非空前缀。
- `stop_reason` 给出停止原因：`code` 沿用 `unknown_ticket / expired_ticket / outside_ticket`，`detail` 区分 `ticket_end`（到票据边界）、`start_at_ticket_end`（起点已在票外）、`start_before_ticket` 与票据失效；`at` 是停止位置，`blocker` 是该位置相邻的活动票（例如斜轨票 `[0,128)` 配请求 `[64,129)`、相邻 `[128,192)` 由他人持有时，返回 `advance_to=128`、64 字节，`blocker` 即相邻票）。
- 从 `128` 起对 `[0,128)` 的票请求，前缀长度为 0。交接撤销旧票后，即使固定读视图仍显示旧票，用旧票重试同一前缀请求也返回零且 `reason=unknown_ticket`：授权核验只按现行版本读取，固定视图不参与放行。
- 前缀、票据行、时钟与相邻占用都来自同一个 `(revision, clock)` 快照；响应回带这两个坐标，可用 `/permit/recheck` 重算。不会把新边界与旧票拼出放行决定。缺省（整段）调用的请求字段、响应键和裁决保持不变。

## 验证

```bash
python3 -m compileall -q spurlatch examples
python3 examples/walkthrough.py handoff
python3 examples/walkthrough.py compact
python3 examples/walkthrough.py concurrent --contrast
python3 examples/walkthrough.py prefix
python3 examples/walkthrough.py prefix-load
python3 examples/walkthrough.py truncation
python3 examples/walkthrough.py refusal
```

`python3 examples/walkthrough.py --help` 列出可独立复演的生产流程。`prefix` 复演斜轨 `[0,128)` 票请求 `[64,129)` 推进到 128、从 128 起零可写、交接后旧票归零、固定视图仍旧票以及自带版本/时钟复核；`prefix-load` 用 128 张活动票、两次交接和后台压实，让四路共发 32 次前缀核验并校验单轮不超过 750 毫秒。重开示例会启动和结束自己的进程，只操作自动创建的临时卷。`recovery` 验证无损退出后重放，`truncation` 加入不完整尾帧，`refusal` 移走临时卷里一个被引用的段。没有单独的测试套件，测试留待后续。

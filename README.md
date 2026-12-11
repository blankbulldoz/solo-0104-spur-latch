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
| POST `/renew-batch` | `tickets`（32 位票号数组，1…1024 张；也接受逗号/空白分隔字符串）、`min_remaining`（整数刻度）。返回 `revision, clock, submitted, kept, extended, results[]`、`updated` 与整组 `grants`。 |
| POST `/release` | `ticket`。返回 `revision, released`。 |
| POST `/clock` | `clock`。严格向前推进，返回 `revision, clock, expired`。 |
| POST `/permit` | `ticket, arena, start, end`。返回 `allowed, reason, revision, clock`，无状态变更。 |
| GET `/grants` | 可用 `arena` 和 `view` 查询活动票。返回 `revision, clock, grants`。 |
| POST `/pin`、`/unpin` | 固定返回 `view, revision`，释放接收 `{ "view": "…" }`。最多 64 张读视图。 |
| POST `/flush`、`/compact` | 返回 202 和任务标识。一次仅运行一个维护任务。 |
| GET `/jobs/{id}` | 查询维护阶段和结果，保留最近 64 条。 |
| GET `/status`、`/ready` | 查看版本、水位、段、重开报告与写入就绪。卷停止写入时 `/ready` 返回 503。 |

逻辑时钟范围为 `0…2⁵³−1`。登记的票据期限严格晚于卷时钟时为活动状态。已确认回执的提交跨重开持久化。若确认尚未收到，完整落盘的提交可能存在，重开后按所见卷状态判定。写入许可与读取时钟都由同一次内部读决定。目录需要支持文件锁、`fsync` 和同目录原子替换。隔离复演用临时目录。

### 批量续期（接班批次）

`POST /renew-batch` 把一批接班票与最低剩余时长 `min_remaining` 作为**同一个提交**办理，全部判定统一取办理瞬间的卷时钟 `clock`（与提交基版本同一次内部读）：

- 对每张票计算 `remaining = until - clock`。只有 `clock < until` 的活动票可办理；
- `remaining >= min_remaining` 的票**保持原期限**，不产生新版本行；
- `remaining < min_remaining` 的票才补足，新期限为 `clock + min_remaining`（即恰好补上差额；差一刻度的票因此只延长一个刻度）；
- 批次中任一票已到期、已释放、已交接或不存在，整批**不写任何行、不推进修订**，返回 409（`error` 为 `batch_expired` 或 `batch_unavailable`，`blockers` 列出每张问题票及原因）；
- 成功回执的 `results` 与请求票一一对应，含每张票的 `until_before/until/remaining_before/remaining/action(kept|extended)/changed/grant`，`grants` 是整组最终票据；所有补足以同一修订的一个 WAL 帧落盘，重开后整组结果完整可复核。

`POST /renew` 的单张形态 `{ticket, until}` 保持严格不变；同一入口也接受批量形态 `{tickets, min_remaining}`（`ticket` 传数组或 `ticket_ids/ids`、`minimum_remaining` 等别名同样受理），语义与 `/renew-batch` 完全一致。别名路径 `/batch-renew`、`/renew_batch` 等价。固定读视图仍钉在提交版本，批量续期不会改变其中的旧期限。浏览器控制台的「批量续期（最低剩余）」可直接粘贴票号清单办理。

## 验证

```bash
python3 -m compileall -q spurlatch examples
python3 examples/walkthrough.py handoff
python3 examples/walkthrough.py compact
python3 examples/walkthrough.py concurrent --contrast
python3 examples/walkthrough.py batch-renew
python3 examples/walkthrough.py truncation
python3 examples/walkthrough.py refusal
```

`batch-renew` 复演接班批次场景：128 张活动票中选 8 张，含一张恰有足够时长、一张只差一刻度；第一轮在普通申请并发与五轮刷段/压实下成功，提交到复核全部期限不超过 750 毫秒；第二轮让一张本可延期的票在办理时恰好到期，整批拒绝且无更新；固定视图保留变更前期限，随后重启并逐张核对第一轮回执对应的完整期限组。

`python3 examples/walkthrough.py --help` 列出可独立复演的生产流程。重开示例会启动和结束自己的进程，只操作自动创建的临时卷。`recovery` 验证无损退出后重放，`truncation` 加入不完整尾帧，`refusal` 移走临时卷里一个被引用的段。没有单独的测试套件，测试留待后续。

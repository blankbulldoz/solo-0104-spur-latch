# 岔栓 SpurLatch

岔栓为共享设备写入方签发独占字节区间票据。票据表示当前卷里的一段写权。接手方可以接走其中一段，原票立即失效，剩余部分取得新票。浏览器可固定提交版本检查历史占用，写入许可始终按现行卷核验。

## 运行

需要 Python 3.12 或更新的 POSIX 环境，无第三方依赖。Linux 本地卷和 macOS 本地工作目录均可使用。

```bash
python3 -m spurlatch --volume .spur-volume --port 8946
```

打开 `http://127.0.0.1:8946/`。示例先为设备域「斜轨」上的「折返」申请 `[0,128)`，期限填 `20`。点表格中的票据缩写可填入核验操作。固定视图后，把 `[32,96)` 交接给「北槽」，分别检查历史占用、旧票拒绝和新票许可。点「释放视图」恢复浏览现行占用。选中「登记完成凭条」可凭作业号留下覆盖范围，表下的「完成凭条」按作业号复查。「刷段」和「压实」会启动后台任务。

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
| POST `/report` | `job, ticket, arena, start, end`。为一次已确认上报登记完成凭条。首次登记返回 `revision, receipt, replayed=false`；同号同内容重送返回原凭条和 `replayed=true`；同号异范围返回 409 `receipt_conflict`；票已交接、到期或范围越界返回 409 且不登记。 |
| POST `/reports` | `items` 为最多 64 项上述对象。按顺序逐项返回 `results`（`outcome` 为 `confirmed`、`replayed` 或 `rejected`）及计数，确认项在同一提交原子落盘。 |
| GET `/receipts` | 可用 `job` 查询单张凭条（无凭条返回 404 `unknown_receipt`），或用 `arena` 过滤。返回 `revision, clock, receipts`。 |
| GET `/grants` | 可用 `arena` 和 `view` 查询活动票。返回 `revision, clock, grants`。 |
| POST `/pin`、`/unpin` | 固定返回 `view, revision`，释放接收 `{ "view": "…" }`。最多 64 张读视图。 |
| POST `/flush`、`/compact` | 返回 202 和任务标识。一次仅运行一个维护任务。 |
| GET `/jobs/{id}` | 查询维护阶段和结果，保留最近 64 条。 |
| GET `/status`、`/ready` | 查看版本、水位、段、重开报告与写入就绪。卷停止写入时 `/ready` 返回 503。 |

逻辑时钟范围为 `0…2⁵³−1`。登记的票据期限严格晚于卷时钟时为活动状态。已确认回执的提交跨重开持久化。若确认尚未收到，完整落盘的提交可能存在，重开后按所见卷状态判定。写入许可与读取时钟都由同一次内部读决定。目录需要支持文件锁、`fsync` 和同目录原子替换。隔离复演用临时目录。

完成凭条只在登记时票据按现行卷仍活动且覆盖上报范围内签发，记录作业号、设备域、范围、持有人、原票期限、登记时的卷时钟与提交序号；票在交接或到期后第一次送达的上报不会取得凭条。凭条与票同层持久化，刷段、压实和重开都不会丢失。

## 验证

```bash
python3 -m compileall -q spurlatch examples
python3 examples/walkthrough.py handoff
python3 examples/walkthrough.py compact
python3 examples/walkthrough.py concurrent --contrast
python3 examples/walkthrough.py receipts
python3 examples/walkthrough.py truncation
python3 examples/walkthrough.py refusal
```

`python3 examples/walkthrough.py --help` 列出可独立复演的生产流程。重开示例会启动和结束自己的进程，只操作自动创建的临时卷。`receipts` 在 128 张活动票、32 项上报的卷上先确认一项，把同一张票的另一范围交接出去并让另一张票到期，再连同普通申请和压实一起批量受理，随后重开核对原凭条可查、同号异范围被区分、过期上报被拒绝。`recovery` 验证无损退出后重放，`truncation` 加入不完整尾帧，`refusal` 移走临时卷里一个被引用的段。没有单独的测试套件，测试留待后续。

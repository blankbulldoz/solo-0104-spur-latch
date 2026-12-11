# SpurLatch 恢复验收套件

面向「段发布调整 / 接班写权开放」窗口的一组**可自动复跑**恢复验收。它不 import
被测服务的运行入口去做函数级调用，而是为每个现场启动真实的
`python3 -m spurlatch` HTTP 子进程、用真实 HTTP 请求驱动，并在进程被
SIGKILL 前把确认回执与观测落盘。

## 运行

```bash
# 全部三个现场（默认阈值：启动/拒绝 ≤ 2000 ms，成功恢复峰值 RSS < 96 MiB）
python3 tests/recovery_acceptance.py
# 或
bash tests/run_acceptance.sh

# 只跑一个现场 / 调整阈值 / 指定独立卷根
python3 tests/recovery_acceptance.py --scenes short
python3 tests/recovery_acceptance.py --max-startup-ms 2000 --max-rss-mib 96
SPUR_ACCEPT_VOLUME_ROOT=/data/spur-accept python3 tests/recovery_acceptance.py
python3 -m tests.recovery_acceptance   # 从仓库根以模块方式运行
```

退出码：`0` 全部通过；`1` 有断言或计量失约；`2` 验收卷/环境准备失败。
机器可读报告写到运行目录的 `report.json`，每个现场的原始 HTTP 日志、
回执、注入描述与结果在 `scenes/<scene>/evidence/`。

## 独立卷

每次运行默认在一个**与仓库工作区不同设备的独立 Linux 文件系统**上建立卷根：
优先 `/dev/shm`（tmpfs 挂载，报告记录 `fstype/mount_point/source/st_dev`），
其次 `$SPUR_ACCEPT_VOLUME_ROOT` 或 `--volume-root` 指定的专用挂载卷，
最后回退系统临时目录。每次运行使用带时间戳与 pid 的唯一目录；
`--work-dir` 可固定目录（重跑会重建其 `scenes/`）。每个现场再拥有独立的
`volume/`（独立 `spur.guard` 卷锁、清单、4 个段与最新 WAL），现场之间互不影响。

> 在无 `CAP_SYS_ADMIN`、无 loop/FUSE 设备的容器里无法新挂文件系统；
> `/dev/shm` tmpfs 是内核提供的独立卷，具备与本地卷一致的 `fsync`/原子替换/
> 文件锁语义，足以覆盖契约中的**进程崩溃**恢复。若验收环境提供专用块卷或
> 挂载点，用 `--volume-root` 指过去即可，套件其余部分不变。

## 共同种子（每个现场独立重建）

1. 真实 HTTP 申请 **128 张活动票**，同一设备域「验收域」，区间为
   `[i*64, i*64+64)`（互不相交、左闭右开、`until=10_000_000`，卷时钟 0）。
2. 每 32 张执行一次 `POST /flush` 并等待后台任务完成，得到 **4 个不可变段**，
   每段 `versions=32`，清单水位 `durable=128`。
3. `POST /pin` 固定 revision 128 的旧读视图；对第 0 张票 `[0,64)`
   执行 `[16,48)` 交接给「接班方」，拿到 revision 129 确认回执：
   接收片 `[16,48)` 一张，残片 `[0,16)`、`[48,64)` 两张。
4. **中断前复核固定视图**：交接后用同一 `view` 查询，仍返回 revision 128
   的原始 128 张票（含旧票完整 `[0,64)`），三张新票不可见。
5. 记录退出前的许可观测（旧票 `unknown_ticket`、接收片/残片 `allowed`、
   越界 `outside_ticket`），把 `receipts.json` fsync 落盘后对种子进程发 SIGKILL。

## 三个现场

| 现场 | 对最新 WAL `tip-...129.wal` 的处置 | 必须成立的验收结论 |
|---|---|---|
| `normal` | 不注入，仅含完整的 revision 129 交接帧 | 2 s 内 `/ready` 200；重放 1 帧、`truncated_bytes=0`；4 段与 128 基线票保留；现行 130 票与回执逐票一致；旧票拒绝、三张接手票可写；重开后可重新固定视图 |
| `short` | 在确认交接帧后追加 30 B 的**不完整尾帧前缀**（完整 12 B 帧头声明载荷 173 B，实际仅 18 B 载荷，内容是一笔 revision 130、含标记新票 `aaaa…` 的事务帧截断） | 首次重开在 2 s 内就绪；报告 `truncated_bytes=30, replayed=1`；WAL 截断后与注入前的确认帧**逐字节相同**；最后确认的交接完整保住；标记的半张新票不在 `GET /grants`、`/permit` 返回 `unknown_ticket`；第二次重开 `truncated_bytes=0`、WAL 大小不变、许可结论不变（不再次截断） |
| `disorder` | 追加两个**帧头/长度/CRC 均完整**、可反序列化的事务帧，序号依次为 130、129（回退失序，第二帧时期望 131） | 被测进程在 2 s 内以**退出码 2 确定拒绝**，stderr 含 `无法打开卷：日志序号不连续：129，预期 131`；HTTP 端口从未通告、`/ready` 从未开放；失败启动前后 WAL 的 sha256 不变（拒绝本身不得改写卷） |

## 计量方法（失约即失败）

- **时延**：`time.perf_counter_ns()` 在 `Popen` 前打点；成功以轮询到
  真实 `GET /latch/v1/ready` 返回 200 且 `ready=true` 为止；拒绝以
  `poll()` 观察到进程退出为止。轮询粒度 2 ms。阈值默认 2000 ms，
  可用 `--max-startup-ms` 覆盖。
- **峰值 RSS**：5 ms 采样 `/proc/<pid>/status` 的 `VmRSS`，并持续记录
  内核高水位 `VmHWM`；就绪瞬间取二者最大值（kB），与 `96*1024` kB 比较，
  必须**严格低于** 96 MiB。阈值可用 `--max-rss-mib` 覆盖。
- 两项数值都写入 `report.json` 与各场景 `*-result.json`；任一硬断言
  （含计量阈值）不满足，该场景判 `fail`，进程退出码为 1。
  用 `--max-rss-mib 20` 或 `--max-startup-ms 30` 可在本机观察到红色失败。

## 与既有复演的关系

`examples/walkthrough.py truncation|refusal|recovery` 是面向演示的单流程
脚本（各自临时卷）；本套件是独立的验收组：固定 4 段/128 票规模、三现场
同种子、旧视图中断前复核、旧票/接手票分别许可观测、二次重开幂等截断、
以及强制的 2 s / 96 MiB 实测闸门与证据落盘。套件只新增 `tests/` 与文档，
不修改 `spurlatch/` 生产代码。

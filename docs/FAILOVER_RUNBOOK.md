# 岔栓夜间接管 / 回退运行手册（Linux 可复跑）

本手册配套 `drill/` 演练框架，给下一班留一套**可直接复跑**的卷接管与回退流程，
包含实际运行配置、计时记录、判定口径和手工命令。全部代码只依赖 Python 3
标准库，按隔离模式 `python3 -I` 运行。

> 最近一次完整演练记录在 `runs/night-drill/`，本手册第 7 节摘录的就是该次实测数据。

---

## 1. 演练对象与不变量

服务 `spurlatch` 为共享设备签发独占字节区间票据，同一卷只允许一个写进程：

* 卷锁是卷目录下 `spur.guard` 上的 `flock(LOCK_EX|LOCK_NB)`；第二个进程挂同一卷
  会拿不到锁，以**退出码 2** 报“卷已由另一进程接管”（卷忙）。
* 每次变更写成带长度与 CRC32 的 WAL 帧，`fsync` 后才回执；重开时**只允许末段的
  不完整尾帧截断**，截断字节数写进 `/status` 的 `recovery.truncated_bytes`。

全程必须维持的许可不变量（针对被交接的那个子区间）：

| 票 | 期望 `/permit` 判定 |
|---|---|
| 接手票（接手方“北槽”） | `allowed=true`（允许） |
| 原票（已在交接提交撤销） | `allowed=false, reason=unknown_ticket`（拒绝） |

注意 `/permit` 即使拒绝也返回 **HTTP 200**，许可结论看 body 的 `allowed`；
HTTP 409 只用于 `transfer/release/renew` 等变更命令。

---

## 2. 卷布局（接管时 4 段、128 张活动票）

* 设备域 `斜轨`，逻辑地址从 0 起。
* 4 个逻辑段，每段覆盖 512 字节；每段切成 **32 张 16 字节宽**的活动票，
  共 **4 × 32 = 128 张**，初始归属 `折返`，期限 `until=10000000`（演练期间不过期）。
* 交接子区间：段 0 内票号索引 8 的源票，跨度 **`[128,144)`**。它是段 `[0,512)`
  与整个域的一个子区间。对它做整票跨度交接给 `北槽`：撤销原票与签发接手票在
  同一个 WAL 提交，**不产生残片、活动票 1→1 守恒**，所以接管时刻卷上仍精确是
  128 张活动票（实测见第 7 节各 `active_ticket_checkpoint`）。

> 若要严格演示“带残片的子区间交接”，可改 `drill/volume_init.py` 用更宽源票交接
> 内部子区间；那样活动票会 1→3，本手册刻意选择数量守恒的整票交接以满足
> “接管时 128 张活动票”。

---

## 3. 实际运行配置

固定接流地址（调用方整个演练只认这一个）：

```
入口（EntryGateway）  127.0.0.1:9010   # HTTP，反向代理 + 就绪闸门
注册表                <run>/registry.json   # 原子替换，入口热加载
后端实例              127.0.0.1:<自动端口>，各自独立 spurlatch 进程
```

关键参数（定义在 `drill/common.py`）：

| 参数 | 值 | 含义 |
|---|---|---|
| `POLL_CLIENTS` | 4 | 四个客户端线程 |
| `POLL_INTERVAL_S` | 0.010 | 轮间等待 10ms |
| `REQUEST_TIMEOUT_S` | 2.0 | 轮询请求超时 |
| `GAP_LIMIT_S` | 2.0 | 接管空窗红线 |
| `PROBE_INTERVAL_S` | 0.05 | 入口后端就绪探查间隔 |
| 段 / 每段票 / 总票 | 4 / 32 / 128 | 卷布局 |

实例身份通过响应头 `X-Instance-Id`（后端）与 `X-Entry-Via`（入口转发标记）回传，
取值为 `old-1 / new-1 / old-2 / new-2`。所有时间戳用**同一面墙钟**
`time.time_ns()`（CLOCK_REALTIME，纳秒）记录，失败与超时同样落盘。

### 入口失败闸门（接手失败绝不交给未就绪实例）

入口每 50ms 探查现任实例的 `/latch/v1/ready`，并在转发前同步复核一次：

* 后端就绪 → 转发，回传后端的 `X-Instance-Id`；
* 无注册表 / 后端未就绪 / 连接失败 → 入口直接回 **HTTP 503**
  （`backend_not_ready` 或 `no_published_instance`，头 `X-Entry-Via: gateway-refused`），
  **不会**把请求转给任何未就绪实例。

---

## 4. 一键复跑

```bash
cd /workspace

# 语法检查
python3 -m compileall -q spurlatch examples drill run_drill.py analyze_run.py

# 完整演练（自动在 runs/ 下建带时间戳目录；或用 --run-dir 指定）
python3 -I run_drill.py --run-dir runs/night-drill

# 只对已有记录重新出报告
python3 -I analyze_run.py runs/night-drill

# 分析器自检：注入“错放票”和“超 2 秒接管”，验证能被抓出
python3 -I selftest_faults.py runs/night-drill
```

运行目录结构：

```
runs/night-drill/
├── config.json          # 实际运行配置与环境
├── registry.json        # 入口当前指向的现任实例
├── events.jsonl         # 全部同一时钟事件（轮询应答、实例、闸门、短尾…）
├── deal.json            # 交接的原票/接手票/子区间
├── final_state.json     # 终态活动票数、修订号、不变量结论
├── analysis.json        # 机读分析（空窗、错放、中断）
├── report.md            # 人读中文值班报告
├── summary.json         # 一页式结论
├── instances/*.log      # 每个实例（含卷忙竞争者）的完整 stdout/stderr
└── spur-volume/         # 演练用的真实持久卷（WAL、catalog、guard）
```

---

## 5. 演练阶段流（编排器自动执行）

| 阶段 | 动作 | 期望 |
|---|---|---|
| 0a | 后端无就绪实例，向固定地址发 permit | 503 `gateway-refused`，无上游身份 |
| 0 | 启动旧实例 `old-1` 挂卷，入口注册 old-1 | `/ready` 200 |
| 1 | 申请 128 张票；确认 `[128,144)` 子区间交接 | 接手票允许、原票拒绝；活动票仍 128 |
| 2 | 四路客户端从固定地址连续轮询，每轮接手票+原票，轮间 10ms | 全部判定正确 |
| 3 | 竞争实例 `contender-1` 挂同一卷 | 退出码 **2（卷忙）**；期间 old-1 仍从固定地址答应接手票、拒绝原票 |
| 4 | **正常退让**：SIGTERM old-1，启动 `new-1` 挂同一卷，入口切到 new-1 | 四路空窗 ≤ 2s；128 票；不变量成立 |
| 5 | **回退演练**：SIGTERM new-1，`old-2` 在同一卷重开，入口切到 old-2 | 四路用**原地址、原子区间**继续核对，结论不变 |
| 6 | **强退**：SIGKILL old-2，给最新 WAL 留 8 字节短尾，启动 `new-2` | 重开截断短尾（`truncated_bytes=8`）；空窗 ≤ 2s；128 票 |
| 7 | 终态核对 | 128 活动票、接手票允许/原票拒绝、身份为 new-2 |
| 8 | 分析出报告 | 无错放、无超 2s 接管 |

### 空窗（接管间隔）口径

对每次身份切变 `旧实例 → 继任实例`，只看接手票的**成功允许**应答：

```
gap = min(四路中第一次收到继任实例允许同一张接手票的时间)
      - max(四路中最后一次收到旧实例允许接手票的时间)
```

空窗内的 503/超时单列为“中断证据”，不计入错放。红线 `gap ≤ 2.0s`。

---

## 6. 手工接管 / 回退命令（不走编排器时）

设卷目录为 `$VOL`，固定入口为 `127.0.0.1:9010`，后端端口自选空闲端口。

```bash
# 旧实例（--instance-id 决定响应头里的实例身份）
python3 -m spurlatch --host 127.0.0.1 --port 8951 --volume "$VOL" --instance-id old-1

# 竞争实例（卷忙时立即退出，echo $? 应为 2）
python3 -m spurlatch --host 127.0.0.1 --port 8952 --volume "$VOL" --instance-id contender; echo $?

# —— 正常退让后的接管 ——
kill -TERM <old-1 pid>                 # 优雅退出，释放 flock
python3 -m spurlatch --host 127.0.0.1 --port 8952 --volume "$VOL" --instance-id new-1
curl -s 127.0.0.1:8952/latch/v1/ready  # 200 后再把入口 registry.json 原子切到 new-1

# —— 回退 ——
kill -TERM <new-1 pid>
python3 -m spurlatch --host 127.0.0.1 --port 8953 --volume "$VOL" --instance-id old-2

# —— 强退 + 短尾后的接管 ——
kill -KILL <old-2 pid>                 # 内核关闭 fd，flock 随之释放
printf '\x53\x50\x57\x31\x00\x00\x10\x00' >> "$VOL"/tip-*.wal   # 末段追加不完整帧
python3 -m spurlatch --host 127.0.0.1 --port 8954 --volume "$VOL" --instance-id new-2
curl -s 127.0.0.1:8954/latch/v1/status # 看 recovery.truncated_bytes
```

切换入口注册表用原子替换（`os.replace` 语义），在新实例 `/ready` 返回 200 之前
**不要**发布；否则入口会持续回 503，而不是把请求送到未就绪实例。

### 回退后的核对（原地址、原测试范围）

```bash
# 固定地址仍是 127.0.0.1:9010，子区间仍是 [128,144)
# 接手票：期望 allowed=true
curl -s -XPOST 127.0.0.1:9010/latch/v1/permit -H 'Content-Type: application/json' \
  -d '{"ticket":"<deal_ticket>","arena":"斜轨","start":128,"end":144}'
# 原票：期望 allowed=false, reason=unknown_ticket
curl -s -XPOST 127.0.0.1:9010/latch/v1/permit -H 'Content-Type: application/json' \
  -d '{"ticket":"<original_ticket>","arena":"斜轨","start":128,"end":144}'
```

票号从 `runs/<run>/deal.json` 取。

---

## 7. 最近一次实测记录（`runs/night-drill`）

运行环境：Python 3.11.2 / Linux aarch64；四路各轮询 799–807 轮，共 6428 条 permit 记录。

### 接管计时（同一墙钟，红线 2.0s）

| 接管 | 空窗 | 空窗内 503 中断（涉及客户端） | 结论 |
|---|---|---|---|
| old-1 → new-1（正常退让） | **0.095 s** | 36 条（0,1,2,3） | ✅ |
| new-1 → old-2（回退） | **0.095 s** | 41 条（0,1,2,3） | ✅ |
| old-2 → new-2（强退+短尾） | **0.081 s** | 38 条（0,1,2,3） | ✅ |

每次切变的“四路最后旧实例允许 / 四路首次继任允许”的完整纳秒时间戳见
`analysis.json.takeover_gaps`。

### 许可不变量与票量

* 成功返回(200)判定 6313 条，**错放 0 条**；接手票正确允许 3156、被错误拒绝 0；
  原票正确拒绝 3157、被错误允许 0。
* 接管空窗内 503 中断共 115 条（`gateway-refused`），分布在全部四个客户端，均为
  切换瞬间后端未就绪，恢复后自动继续，不算错放。
* 每个接管后的 `active_ticket_checkpoint` 均为 **128**，修订号稳定在 129。
* 卷忙竞争者 `contender-1` 退出码 **2**，日志尾：`无法打开卷：卷已由另一进程接管`。
* 强退短尾：`tip-…wal` 23298 → 23306 字节；new-2 重开报告
  `recovery = {replayed: 129, truncated_bytes: 8, open_ms: 2.443}`。
* 失败闸门演示：无就绪后端时固定地址回 503，`X-Instance-Id` 为空、
  `X-Entry-Via=gateway-refused`。

### 值班员怎么用记录判断

1. **票有没有错放**：看 `report.md` 第 1 节与 `analysis.json.verdict_audit`。
   `misplaced_count` 必须为 0；接手票/原票各自的“错误”计数必须为 0。
2. **哪次接管超 2 秒**：看 `report.md` 第 2 节与
   `analysis.json.takeover_gaps[*].within_limit`；`over_limit_takeovers` 非空即超限，
   条目直接给出 `旧→新` 身份和秒数。
3. 分析器本身的抓错能力由 `selftest_faults.py` 守护：注入错放票与 5 秒空窗后，
   必须分别报出 `misplaced=1` 与 `over_limit=['old-2->new-2']`。

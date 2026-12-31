# workflow lite 契约（V2 公开核心版）

## 1. 节点

每个节点声明：`id / stage / kind / depends_on / produces / write_scopes`。
只有 `depends_on` 里的节点全部通过，节点才可调度；`serial` 模式下还要求所有更早阶段（`stage` 更小）的节点全部通过。

| kind | 通过条件 | 失败条件 |
|---|---|---|
| `work` | `produces` 声明的产物都存在且非空（目录需含文件） | 不会失败，只会等待 |
| `confirm` | 账本里有 `confirmed` 事件（一次性确认码，`nonce = sha256("confirm\|" + demand_digest + "\|" + input_digest)[:12]`） | 确认码不对 / 已用过 → 拒绝 |
| `verify` | 引擎真跑 `demand/verify-commands.json` 的每条命令，全部 `exit_code == 0` | 缺文件 / 非法 JSON / 任一命令非 0 / 超时 120s |
| `review` | `produces` 指向的回执 JSON：`verdict ∈ PASS / PASS_WITH_NOTE`、`reviewer` 与 `session_id` 非空、`subject_sha256 == 节点输入摘要` | 缺回执=等待；摘要不符、`REJECT`（无锚点视无效）、`BLOCKED` → 失败 |

节点的输入摘要 `input_digest` = 所有 `depends_on` 节点产物摘要的哈希（`sha256(canonical({dep: 产物摘要}))`）。
上游产物任何改动都会改变下游的输入摘要：确认码随之失效，审查回执随之失配。这就是「同版冻结」。

## 2. 两种调度模式

| 模式 | 参数 | 规则 |
|---|---|---|
| serial | `-f`（默认） | 阶段间设屏障：stage 更小的节点全部通过，才调度当前阶段节点；阶段内按依赖并行 |
| 全局依赖 | `-x` | 不设阶段屏障，只按 `depends_on` 调度 |

同一引擎、同样门禁，只有调度范围不同。模式在 `begin` 时冻结：之后换档报 `MODE_MISMATCH`，同时给 `-f -x` 报 `MODE_CONFLICT`（退出码 2）。

## 3. 事件账本

`events.jsonl` 只追加，每条含 `seq / event / node / data / prev / hash`，`hash = sha256(prev + "\n" + canonical({seq,event,node,data}))`。
事件类型：`run_began`、`node_passed`、`node_failed`、`confirmed`、`node_retried`、`run_accepted`。
`state.json` 是账本的投影，可随时重建。`verify` 重算整条链，任一条被改即报 `VERIFY FAIL`。
边界：能发现改内容、插条目、改顺序；发现不了把末尾整条删掉。

## 4. 退出码

| 码 | 含义 |
|---|---|
| 0 | 成功（`advance`：已收口 `run_accepted`） |
| 1 | 失败（验证命令不过 / 审查 REJECT 等） |
| 2 | 用法或配置错误（`MODE_CONFLICT` / `MODE_MISMATCH` / `RUN_EXISTS`） |
| 10 | 等待（等产物 / 等确认 / 等审查） |

## 5. 重试

`retry --node <id>` 只对 `failed` 节点有效；`attempts` 每节点上限 2，用满后拒绝，转人处理。
重试不改上游摘要：下游审查必须重看同一份输入。

## 6. 公开核心版没包含什么

完整版 V2 还有：32 节点默认计划、9 并发槽调度、写域冲突检测与 `OUTPUT_CONFLICT`、
隔离工作区快照与只读输入、每节点独立 worker 会话（含只读审查者）、HMAC 签名与回执密钥派生、
`resume` / 控制面（pause / stop / reduce-concurrency）、运行报告（耗时 / 等待 / 并发峰值）、
拆分并行 `code-<id>` 工包等。它们不随本仓分发；本仓只保留能独立跑通的最小闭环与两模式差异。

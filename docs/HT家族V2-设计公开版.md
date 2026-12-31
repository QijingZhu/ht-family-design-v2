# HT 家族 V2（workflow lite）· 设计公开版

> 本文是 V2 的公开设计说明，配套代码只包含能从零跑通的最小闭环（见第五节）。
> V1 的设计说明在另一个仓库：HT 家族 V1（[ht-family-design](https://github.com/QijingZhu/ht-family-design)）。

## 1. 一页总览

V2 是 HT 家族的**精简单执行器**：一套命令行、一条事件账本、一个状态投影、一条调度链。

| 项 | V2 的答案 |
|---|---|
| 核心对象 | 一张**冻结的工件 DAG**：每个节点声明依赖、产物、写域、所在阶段 |
| 两种模式 | `-f`（serial）：四阶段之间设屏障，阶段内按依赖并行；`-x`：不设阶段屏障，按工件依赖全局调度 |
| 确认门 | 阶段 1 末唯一确认节点；一次性确认码绑定上游产物摘要，上游改了确认码就变 |
| 验证门 | 引擎真跑 `demand/verify-commands.json`，不看 worker 自报「测试通过」 |
| 审查门 | 独立审查者写回执 JSON，`subject_sha256` 必须等于该节点的输入摘要；`REJECT` 必须带锚点 |
| 账本 | `events.jsonl` 只追加、哈希成链；`state.json` 只是投影（删了可按账本重建）；`verify` 重算链并与 `state.json`、`run.json` 及计划摘要对账 |
| 失败处理 | 节点失败 → `retry`（每节点最多重试 1 次，即最多 2 次尝试）→ 用满后拒绝再重试，转人处理 |

## 2. V2 要解决 V1 的哪些问题

| V1 的问题 | V2 的处理 |
|---|---|
| 控制脚本散落多份、口径靠记忆 | 一个脚本 `workflow_lite.py`：begin / advance / status / confirm / retry / verify |
| 四阶段严格串行，阶段内没有依赖的工序也只能排队等 | `-f` 阶段内部也按依赖并行；`-x` 连阶段屏障都可以去掉 |
| 验证只看自报的 JSON、审查只看回执里的 reviewer 字段 | 验证 = 真跑命令；审查 = 输入摘要绑定（`subject_sha256`）+ 必填 `reviewer` / `session_id` + REJECT 锚点 |
| 确认、重试、恢复各有一套说法 | 统一成状态机：`pending / waiting_confirmation / waiting_review / passed / failed`，任何变化都进账本 |
| 为求快加「快速档」，门禁只记录不拦截 | V2 去掉强度不同的快速档：**两种模式门禁强度完全相同**，只差调度范围 |

**与 V1 同名不同义**，特别注意：

| 参数 | V1 里是什么 | V2 里是什么 |
|---|---|---|
| `-f` | 快速档（少审查席位、门禁只记录不拦） | serial 调度（四阶段间设屏障，门禁不降级） |
| `-x` | 工件 DAG 节点流水线模式 | 全局依赖调度（同一张 DAG 去掉阶段屏障） |

## 3. 两种模式的特点

| 维度 | `-f` serial（默认） | `-x` 全局依赖 |
|---|---|---|
| 屏障 | 阶段 N 的节点要等所有更早阶段节点通过 | 无阶段屏障，只看 `depends_on` |
| 阶段内并行 | 有：同一阶段内无依赖的节点可并行 | 有 |
| 能提前跨阶段跑 | 不能。例如 `verify` 只依赖 `code`，但 `-f` 下要等阶段 3 的 `code-style` 也通过 | 能。`code` 一通过就立刻跑 `verify` |
| 适用 | 常规需求，想要清楚的阶段验收边界 | 阶段内/阶段间有可并行工序，想压缩总耗时 |
| 风险 | 总耗时更长 | 越早执行的下游节点输入越早冻结；上游后来被改，下游输入摘要会变、审查回执失配（已通过的节点不会自动回跑） |

共同点：模式在 `begin` 时**冻结**（之后换档报 `MODE_MISMATCH`，同时给 `-f -x` 报 `MODE_CONFLICT`）；
同一个运行目录重复 `begin` 是幂等的；默认不给参数等价于 `-f`。

## 4. 机制清单（每个机制解决什么问题）

| 机制 | 解决什么问题 | 怎么工作 |
|---|---|---|
| 工件 DAG | 「下一步该干嘛、能不能开跑」靠人记 | 节点声明 `depends_on`；依赖节点全通过才可调度 |
| 两种调度模式 + 模式冻结 | 想并行压时间，又不想并行把门禁冲掉 | `-f` 加阶段屏障，`-x` 去掉屏障；强度相同；模式建档冻结 |
| 确认门（一次性确认码） | 确认流于口头、确认后又悄悄改上游 | 节点先停 `waiting_confirmation`（上游产物齐了、跑过 advance 才会出现）；`confirm` 命令校验依赖已通过 + 节点在等待态 + 确认码等于 `sha256("confirm|" + 需求摘要 + "|" + 输入摘要)[:12]`；确认码一次性，上游变 → 确认码变 |
| 验证门（真跑命令） | 「测试通过」是 worker 自己说的 | 读 `demand/verify-commands.json`（argv 数组，不经 shell），真跑每条命令，记退出码 / 耗时 / 输出尾巴，全 0 才通过；需求快照被改过（摘要对不上）直接拒绝 |
| 独立审查回执 | 自己审自己、审的是旧版本 | 回执 JSON 必填 `verdict` / `reviewer` / `session_id` / `subject_sha256`；`subject_sha256` 必须等于当前输入摘要；`REJECT` 必须带 `anchors`，不带视为无效否决；终审 `final-review` 的输入直接含 `code` 产物，代码被改过就失配 |
| 哈希链事件账本 | 事后说不清发生了什么、被人改过看不出 | `events.jsonl` 只追加，每条 `hash = sha256(prev + 内容)`；`verify` 重算整条链，并与 `state.json`、`run.json`、计划摘要对账：手改状态、手改模式、改计划内容都会报 `VERIFY FAIL`；`advance` / `confirm` / `retry` 开头先跑同一套核对，对不上直接拒绝 |
| 状态投影 | 状态散落多个文件，互相对不上 | `state.json` 由账本推导：删了能按账本重建，改了过不了 `verify`，`advance` / `confirm` / `retry` 也会直接拒 |
| 有限重试 | 失败无限重试、越修越乱 | `retry` 只对 `failed` 节点有效；每节点最多重试 1 次（总尝试 2 次）；用满后拒绝再重试，提示转人处理 |
| 终态收口 | 「到底算不算完成」没有明确判据 | 终端节点通过才追加 `run_accepted`；`advance` 从此刻起稳定返回 0 |

完整版 V2 里还有（不随本仓分发）：写域与资源冲突检测、隔离工作区与只读输入快照、每节点独立 worker 会话与只读审查者、
HMAC 回执签名与密钥派生、控制面（pause / stop / 取消 / 降并发）、运行报告（耗时 / 等待 / 并发峰值）等。

## 5. 公开核心版的范围

| 在本仓里 | 不在本仓里 |
|---|---|
| `workflow_lite.py`：引擎 + 门禁 + 账本，单文件标准库 | 完整版 32 节点默认计划（本仓 11 节点缩小计划） |
| 11 节点计划：阶段 1 三工作节点 + 确认；阶段 2 设计 + 审查 + 冻结；阶段 3 编码 + 风格；阶段 4 验证 + 终审 | 9 并发槽调度、写域冲突、隔离工作区 |
| 两种模式与差异（有自测覆盖） | worker 适配层（接真实会话 / 子代理） |
| 自测 19 项 | 完整版 128 项测试不随本仓分发 |

## 6. 参考的 Claude / Anthropic 官方资料

V2 的设计参考了下列公开资料（2026-12 核对过可访问）：

| 资料 | 链接 | V2 借了什么 |
|---|---|---|
| Building Effective Agents（2024-12） | https://www.anthropic.com/engineering/building-effective-agents | workflow 与 agent 的区分、orchestrator-workers、evaluator-optimizer —— V2 的外形（固定编排 + 独立评审） |
| How we built our multi-agent research system（2025-06） | https://www.anthropic.com/engineering/multi-agent-research-system | lead 拆解委派、并行子代理、按复杂度缩放；V2 借并行调度，**不借**动态拆解（V2 计划是冻结的） |
| Claude Code · Skills | https://code.claude.com/docs/en/skills | SKILL.md 的职责说明与按需加载；V2 交付入口写成 skill |
| Claude Code · Sub-agents | https://code.claude.com/docs/en/sub-agents | 独立子代理做审查者（独立上下文，不带主会话推理） |
| Claude Code · Hooks | https://code.claude.com/docs/en/hooks | 「沉默不放行」原则（不输出明确放行就不算放行）→ 确认门、验证门都要求明确凭证 |
| Claude Code · Best practices（含 `/code-review`） | https://code.claude.com/docs/en/best-practices | fresh-context 审查、审查者只读工具集；V2 的审查回执要求 `session_id` 独立 |
| Claude Code · Permission modes（含 plan mode） | https://code.claude.com/docs/en/permission-modes | 计划先冻结、批准后才动手 → 确认门 + 设计冻结 |
| Claude Code · Memory（CLAUDE.md） | https://code.claude.com/docs/en/memory | 项目约定常驻、其余按需加载的长上下文分层思路 |
| Agent Skills 开放标准 | https://agentskills.io | 技能目录结构与渐进披露 |
| Model Context Protocol | https://modelcontextprotocol.io | 外部能力统一端口（完整版里用于 worker/工具接入） |

说明：除第一份《Building Effective Agents》在设计记录里被明文引用过外，其余属事后对标核对的出处；每一条都写明了「借了什么、没借什么」。

## 7. 边界（它不做什么）

- **不评判方案对错**：引擎只核对可验证的事实（产物在不在、命令过不过、摘要对不对、回执齐不齐）。
- **账本不防截尾**：能发现改内容、插条目、改顺序；发现不了把末尾整条删掉（单机工具，无外部锚点）。
- **已通过的节点不自动回跑**：确认之后再改上游产物，已通过节点不会回退；失配在下游的输入摘要上暴露（审查回执失配），要重来请新建 run。
- **不是无人值守**：确认门必须人过；重试用满后转人。
- **公开核心版不含并发与隔离**：完整版的并发槽、写域冲突、只读工作区不在本仓。
- 机制有效性目前靠真实踩坑反证，尚未做消融实验。

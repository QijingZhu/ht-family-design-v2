# HT 家族 V2 · workflow lite（公开版）

> V2 版 AI 研发交付工作流：一张冻结的工件 DAG + 一套引擎 + 两种调度模式，把「AI 说做完了」变成可复算的证据链。
> V1 在另一个仓库：[ht-family-design](https://github.com/QijingZhu/ht-family-design)。
> 设计说明见 [docs/HT家族V2-设计公开版.md](docs/HT家族V2-设计公开版.md)。

---

## 一、它解决什么问题

| 问题 | 常见表现 | V2 怎么处理 |
|---|---|---|
| **下一步靠人记** | 哪些工序能并行、谁等谁，全靠口头约定 | 冻结的工件 DAG：每个节点声明依赖和产物，依赖全过才能调度 |
| **想并行又怕冲门禁** | 一快就跳过验收 | 两种模式（`-f` serial / `-x` 全局依赖）**门禁强度完全相同**，只差调度范围 |
| **「测试通过」是自报的** | worker 说跑过了，没人复验 | 验证节点由引擎真跑 `verify-commands.json`，记录退出码和输出 |
| **审的是旧版本 / 自己审自己** | 审查回执对不上当前产物 | 回执必须带 `subject_sha256`（等于当前输入摘要）、`reviewer`、`session_id`；`REJECT` 必须带锚点 |
| **确认后又悄悄改上游** | 确认流于形式 | 一次性确认码绑定上游产物摘要：上游一变，旧码立刻失效 |
| **事后说不清** | 重试几次、谁改了什么 | 事件账本只追加、哈希成链，随时可重算 |

---

## 二、里面有什么

| 路径 | 是什么 |
|---|---|
| `docs/HT家族V2-设计公开版.md` | 设计说明：两种模式、机制清单、参考的 Claude 官方资料、边界 |
| `skills/ht-req-workflow-v2/` | V2 交付入口（skill） |
| `skills/ht-shared-v2/` | 共享内核：契约规则 + 调度脚本（目录名带 `-v2`，可与 V1 同时安装） |
| `skills/ht-shared-v2/rules/workflow-lite-contract.md` | 节点类型、通过条件、账本、退出码、重试 |
| `skills/ht-shared-v2/scripts/workflow_lite.py` | 引擎：`begin / advance / status / confirm / retry / verify`（单文件，只用标准库） |
| `tests/` | 自测（19 项，unittest） |
| `install.sh` | 一键安装 / 卸载 |

> 这是**公开核心版**：11 节点缩小计划 + 引擎 + 门禁 + 账本。完整版的 32 节点计划、并发槽、写域冲突、隔离工作区、worker 适配层不随本仓分发。

---

## 三、一键安装

要求：有 `python3`（3.8+）。

```sh
git clone https://github.com/QijingZhu/ht-family-design-v2.git
cd ht-family-design-v2
./install.sh
```

装完会提示 2 个目录已就位（`ht-req-workflow-v2` + `ht-shared-v2`），重启会话后在 Claude Code 里输入 `/ht-req-workflow-v2` 使用。

其他用法：

```sh
./install.sh --dir <你的 skills 目录>   # 装到指定目录（如项目里的 .claude/skills）
./install.sh --uninstall                 # 卸载（只删本仓装进去的目录）
./install.sh --dry-run                   # 只打印会做什么，不写盘
```

---

## 四、怎么用

### 方式 1：交给 skill 跑

```
/ht-req-workflow-v2 给待办工具加一个 JSON 导出功能
```

skill 会按 `begin → advance → 补产物 → 确认 → 审查回执 → 收口` 的节奏调用引擎。

### 方式 2：手动跑引擎

```sh
WL="python3 ~/.claude/skills/ht-shared-v2/scripts/workflow_lite.py"
RUN=./run-001
DEMAND=./demand                 # 需求材料 + verify-commands.json

# 1) 建档并冻结模式（-f serial 默认 / -x 全局依赖）
$WL begin --run-dir $RUN --demand $DEMAND -f

# 2) 推进（退出码：0 收口 / 1 失败 / 2 用法或配置错误、对账失败 / 10 等待）
$WL advance --run-dir $RUN

# 3) 等产物、等确认时按提示补齐：
#    - 产物写到 $RUN/requirements/… design/… code/… 等
#    - 确认：先 advance 让节点进入 waiting_confirmation，再
#      $WL confirm --run-dir $RUN --by 你的名字 --nonce <status 显示的确认码>
#    - 审查：独立审查者写 $RUN/review/*.json，subject_sha256 用 status 显示的值

# 4) 看状态 / 重试 / 验账本
$WL status --run-dir $RUN
$WL retry  --run-dir $RUN --node verify
$WL verify --run-dir $RUN
```

`verify-commands.json` 示例：

```json
[
  {"name": "code-exists", "cmd": ["python3", "-c", "import pathlib; assert pathlib.Path('code/main.py').exists()"]}
]
```

### 两种模式怎么选

- `-f`（默认）：四阶段之间设屏障，阶段内并行；阶段边界清楚。
- `-x`：不设阶段屏障，只按产物依赖调度；例如 `verify` 只依赖 `code`，`code` 一就绪就立刻跑，不用等阶段 3 的 `code-style`。

---

## 五、跑自测

```sh
python3 -m unittest discover -s tests -v
```

覆盖：模式互斥/冻结/幂等、serial 与 `-x` 的调度差异、确认门未到不许确认、确认码错与重用、上游变动后确认码失效、
审查回执规则（缺回执 / 摘要不符 / REJECT 无锚点）、终审绑定代码内容、验证命令通过与失败重试上限、需求快照防改、
账本链完整与篡改检测、删 state.json 按账本重建、手改 state.json / run.json / 计划内容被 verify 查出、
advance / confirm / retry 开头对账并拒绝被改过的状态、模式或计划、终态收口。

---

## 六、边界（它不做什么）

- **不评判方案对错**：只核对可验证的事实。
- **账本不防截尾**：能发现改内容、插条目、改顺序；发现不了把末尾整条删掉。
- **已通过的节点不自动回跑**：确认后再改上游产物，失配在下游输入摘要上暴露（审查回执失配）；要重来请新建 run。
- **不是无人值守**：确认门必须人过；重试用满转人。
- **公开核心版不含并发与隔离**：并发槽、写域冲突、隔离工作区在完整版。
- 机制有效性靠真实踩坑反证，尚未做消融实验。

---

## 许可

MIT License，见 [LICENSE](LICENSE)。

---
name: ht-req-workflow-v2
description: HT 家族 V2 交付入口：一条需求从需求理解、方案设计、编码实施到验证交付，用一张冻结的工件 DAG 推进；支持 -f（serial，阶段间屏障）与 -x（全局依赖调度）两种模式，带确认门、验证门、独立审查回执和哈希链事件账本。用户说「走 V2 流程 / 用 workflow lite 跑这条需求」时使用。
---

# ht-req-workflow-v2 · V2 交付入口

V2 只有一套引擎：`ht-shared-v2/scripts/workflow_lite.py`（安装在 `~/.claude/skills/ht-shared-v2/scripts/`）。
规则细节看 `../ht-shared-v2/rules/workflow-lite-contract.md`。

## 一条需求的走法

1. **准备需求目录**：写入需求描述（`demand.md` 等）和 `verify-commands.json`（验收命令数组，
   每项 `{"name": "...", "cmd": ["可执行文件", "参数1", ...]}`；引擎会真跑这些命令，不看自报的「测试通过」）。
2. **建档并选模式**：
   - `workflow_lite.py begin --run-dir <运行目录> --demand <需求目录> -f` —— serial：四阶段之间设屏障，阶段内按依赖并行（默认）
   - `workflow_lite.py begin --run-dir <运行目录> --demand <需求目录> -x` —— 全局依赖调度：不设阶段屏障，谁的上游产物齐了谁先跑
   - 模式在 begin 时冻结，之后不能换；同一个运行目录重复 begin 是幂等的，需求变了会报 `RUN_EXISTS`。
3. **推进**：`workflow_lite.py advance --run-dir <运行目录>`
   - 退出码 `0` = 已收口，`1` = 有节点失败，`10` = 等待（等产物 / 等确认 / 等审查）。
4. **按 status 的提示补齐产物**：产物写进运行目录里计划声明的路径（`requirements/…`、`design/…`、`code/…` 等），再 `advance`。
5. **确认门**：`user-confirm` 节点进入 `waiting_confirmation` 后，把 `status` 里显示的确认码（一次性，绑定上游产物摘要）交给人确认，
   由人执行 `workflow_lite.py confirm --run-dir <运行目录> --by <名字> --nonce <确认码>`。
   注意：必须先 `advance` 让上游产物齐、节点进入等待态，`confirm` 才会被接受；上游产物变过，旧确认码立刻失效。
6. **审查门**：`design-review` / `final-review` 停下时，`status` 输出 `subject_sha256`。
   换一个独立审查者（独立会话 / 独立子代理），只读当前产物给出回执 JSON：
   ```json
   {"verdict": "PASS|PASS_WITH_NOTE|REJECT|BLOCKED", "reviewer": "…", "session_id": "…",
    "subject_sha256": "<status 显示的值>", "anchors": ["文件:行号"]}
   ```
   写到计划声明的 `review/*.json`。`REJECT` 必须带锚点，否则无效；摘要不符即失败。
7. **失败与重试**：失败节点先修，再 `workflow_lite.py retry --run-dir <运行目录> --node <节点>` 后 `advance`；
   每个节点最多重试 1 次（总尝试 2 次）；用满后引擎拒绝再重试，提示转人处理。
8. **收口**：终端节点 `final-review` 通过后，账本追加 `run_accepted`，`advance` 返回 0。
   随时 `workflow_lite.py verify --run-dir <运行目录>` 重算事件链并与 state / run.json / 计划摘要对账，确认账本没被改过。

不要做的事：不要跳过确认门直接改 state；不要自己给自己写审查回执；不要绕过 verify 命令。

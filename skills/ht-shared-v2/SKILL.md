---
name: ht-shared-v2
description: HT 家族 V2 的共享内核（不单独触发）：workflow lite 的节点契约、门禁规则与公共脚本 workflow_lite.py。被 ht-req-workflow-v2 引用。
---

# ht-shared-v2 · V2 共享内核

不单独触发，由 `ht-req-workflow-v2` 引用。

| 文件 | 用途 |
|---|---|
| `rules/workflow-lite-contract.md` | 节点类型、通过条件、事件账本、退出码、模式差异 |
| `scripts/workflow_lite.py` | 调度器 + 门禁 + 账本（单文件，只用 python3 标准库） |

快速自检：

```sh
python3 scripts/workflow_lite.py --help
```

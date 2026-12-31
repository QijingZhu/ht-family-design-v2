#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HT 家族 V2 · workflow lite 公开核心版（只用标准库）。

一个能跑起来的最小闭环：
  - 冻结的工件 DAG：节点声明 depends_on / produces / write_scopes
  - 两种调度模式：-f（serial，四阶段之间设屏障，阶段内并行）
                  -x（不设阶段屏障，只按工件依赖全局调度）
  - 确认门：一次性确认码 + 输入摘要绑定（需求或上游产物变了，确认码就变）
  - 验证门：引擎真跑 demand/verify-commands.json 里的命令，不看 worker 自报
  - 独立审查回执：subject_sha256 必须等于同版输入摘要，REJECT 必须带锚点
  - 哈希链事件账本：只追加，verify 可重算

子命令：
  begin    --run-dir DIR --demand DIR [-f|-x]      建档：冻结模式、计划、需求快照
  advance  --run-dir DIR                          推进可执行节点
  status   --run-dir DIR                          看状态（等待中的确认码 / 审查摘要）
  confirm  --run-dir DIR --by NAME --nonce CODE   人工确认（一次性确认码）
  retry    --run-dir DIR --node ID                失败节点重试（每节点最多 2 次）
  verify   --run-dir DIR                          重算事件链，验账本没被改过

退出码：
  0  成功（advance 时：已收口）
  1  失败（verify 门不过 / 审查 REJECT 等）
  2  用法或配置错误（MODE_CONFLICT / MODE_MISMATCH / RUN_EXISTS 等）
  10 等待中（等产物 / 等确认 / 等审查）
"""

import argparse
import contextlib
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows 无 fcntl：不加锁，其余照常
    fcntl = None

SCHEMA = "ht-workflow-lite-public/v1"
NODE_KINDS = ("work", "confirm", "verify", "review")
VERDICTS = ("PASS", "PASS_WITH_NOTE", "REJECT", "BLOCKED")
MAX_ATTEMPTS = 2
VERIFY_TIMEOUT = 120

# 默认计划（公开核心版缩小版）：11 个节点，保留 V2 的骨架与两模式差异。
# V2 完整版是 32 个节点；这里保留：无依赖的准备节点、四阶段、确认门、
# 验证门、独立审查、以及「-x 能跨阶段提前跑 verify，-f 不行」这个关键差异。
PLAN = [
    {"id": "req-scope", "stage": 1, "kind": "work", "depends_on": [],
     "produces": ["requirements/scope.md"], "write_scopes": ["requirements/"]},
    {"id": "req-lens", "stage": 1, "kind": "work", "depends_on": [],
     "produces": ["requirements/lens.md"], "write_scopes": ["requirements/"]},
    {"id": "align", "stage": 1, "kind": "work", "depends_on": ["req-scope", "req-lens"],
     "produces": ["requirements/aligned.md"], "write_scopes": ["requirements/"]},
    {"id": "user-confirm", "stage": 1, "kind": "confirm", "depends_on": ["align"],
     "produces": [], "write_scopes": []},
    {"id": "design-core", "stage": 2, "kind": "work", "depends_on": ["user-confirm"],
     "produces": ["design/design.md"], "write_scopes": ["design/"]},
    {"id": "design-review", "stage": 2, "kind": "review", "depends_on": ["design-core"],
     "produces": ["review/design-review.json"], "write_scopes": ["review/"]},
    {"id": "design-freeze", "stage": 2, "kind": "work", "depends_on": ["design-review"],
     "produces": ["design/frozen.md"], "write_scopes": ["design/"]},
    {"id": "code", "stage": 3, "kind": "work", "depends_on": ["design-freeze"],
     "produces": ["code/"], "write_scopes": ["code/"]},
    {"id": "code-style", "stage": 3, "kind": "work", "depends_on": ["design-freeze"],
     "produces": ["code-style/report.md"], "write_scopes": ["code-style/"]},
    {"id": "verify", "stage": 4, "kind": "verify", "depends_on": ["code"],
     "produces": ["verification/verify.json"], "write_scopes": ["verification/"]},
    {"id": "final-review", "stage": 4, "kind": "review",
     "depends_on": ["verify", "code-style", "code"],
     "produces": ["review/final-review.json"], "write_scopes": ["review/"]},
]
TERMINAL = "final-review"


def canonical(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def digest_path(path):
    path = Path(path)
    if path.is_dir():
        entries = []
        for f in sorted(path.rglob("*")):
            if f.is_file():
                entries.append([str(f.relative_to(path)), hashlib.sha256(f.read_bytes()).hexdigest()])
        return sha256_text(canonical(entries))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def digest_dir(path):
    files = []
    for f in sorted(Path(path).rglob("*")):
        if f.is_file():
            files.append([str(f.relative_to(path)), hashlib.sha256(f.read_bytes()).hexdigest()])
    return sha256_text(canonical(files))


@contextlib.contextmanager
def locked(run_dir):
    if fcntl is None:
        yield
        return
    with open(Path(run_dir) / ".lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


# ---------- 账本 ----------

def read_events(run_dir):
    path = Path(run_dir) / "events.jsonl"
    out = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def event_hash(prev, body):
    return sha256_text(prev + "\n" + canonical(body))


def append_event(run_dir, events, kind, node, data):
    prev = events[-1]["hash"] if events else "GENESIS"
    body = {"seq": len(events) + 1, "event": kind, "node": node, "data": data}
    ev = dict(body)
    ev["prev"] = prev
    ev["hash"] = event_hash(prev, body)
    with open(Path(run_dir) / "events.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(ev, ensure_ascii=False, sort_keys=True) + "\n")
    events.append(ev)
    return ev


def verify_chain(events):
    prev = "GENESIS"
    for i, ev in enumerate(events, 1):
        if ev.get("seq") != i:
            return False, "第 %d 条 seq 对不上（%r）" % (i, ev.get("seq"))
        if ev.get("prev") != prev:
            return False, "第 %d 条 prev 链断开" % i
        body = {k: ev.get(k) for k in ("seq", "event", "node", "data")}
        if event_hash(prev, body) != ev.get("hash"):
            return False, "第 %d 条 hash 对不上（内容被改过）" % i
        prev = ev["hash"]
    return True, "链完整，共 %d 条" % len(events)


def has_event(events, kind, node):
    return [e for e in events if e.get("event") == kind and e.get("node") == node]


# ---------- 状态与摘要 ----------

def load_run(run_dir):
    return json.loads((Path(run_dir) / "run.json").read_text(encoding="utf-8"))


def load_state(run_dir):
    path = Path(run_dir) / "state.json"
    if not path.exists():
        # state.json 是账本的投影：丢了就按账本重建（等待态由下一次 advance 重新算出）
        run = load_run(run_dir)
        state = replay_state(read_events(run_dir), run["plan"])
        save_state(run_dir, state)
        return state
    return json.loads(path.read_text(encoding="utf-8"))


def save_state(run_dir, state):
    (Path(run_dir) / "state.json").write_text(
        json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def replay_state(events, plan):
    st = {"schema": SCHEMA, "accepted": False,
          "nodes": {n["id"]: {"status": "pending", "attempts": 1} for n in plan}}
    for ev in events:
        kind, nid, data = ev.get("event"), ev.get("node"), ev.get("data") or {}
        node = st["nodes"].get(nid)
        if node is not None:
            if kind == "node_passed":
                node["status"] = "passed"
            elif kind == "node_failed":
                node["status"] = "failed"
                node["reason"] = data.get("reason", "")
            elif kind == "node_retried":
                node["status"] = "pending"
                node["attempts"] = data.get("attempt", node["attempts"])
                node.pop("reason", None)
        if kind == "run_accepted":
            st["accepted"] = True
    return st


def ledger_vs_state(state, replay):
    """账本重放结果与 state.json 对账；对不上返回说明，对得上返回空串。"""
    if bool(state.get("accepted")) != replay["accepted"]:
        return "accepted 标记对不上（state=%r 账本=%r）" % (state.get("accepted"), replay["accepted"])
    for nid, rv in replay["nodes"].items():
        sv = (state.get("nodes") or {}).get(nid)
        if sv is None:
            return "state.json 缺节点 %s" % nid
        if sv.get("attempts") != rv["attempts"]:
            return "%s 尝试次数对不上（state=%r 账本=%r）" % (nid, sv.get("attempts"), rv["attempts"])
        rs, ss = rv["status"], sv.get("status")
        if rs == "passed" and ss != "passed":
            return "%s 账本已通过但 state=%s" % (nid, ss)
        if rs == "failed" and ss != "failed":
            return "%s 账本已失败但 state=%s" % (nid, ss)
        if rs == "pending" and ss in ("passed", "failed"):
            return "%s 账本没有结论但 state=%s（state.json 被改过？）" % (nid, ss)
    return ""


def demand_intact(run_dir, run):
    return digest_dir(Path(run_dir) / "demand") == run["demand_digest"]


def verify_all(run_dir):
    """核对四件事：事件链完整、run.json 与建账事件一致、计划内容与 plan_digest 一致、state.json 与账本重放一致。"""
    events = read_events(run_dir)
    ok, msg = verify_chain(events)
    if not ok:
        return False, msg
    run = load_run(run_dir)
    if sha256_text(canonical(run.get("plan"))) != run.get("plan_digest"):
        return False, "run.json 的 plan 内容与 plan_digest 对不上（计划被改过？）"
    first = events[0] if events else {}
    began = first.get("data", {}) if first.get("event") == "run_began" else {}
    for key in ("mode", "demand_digest", "plan_digest"):
        if began.get(key) != run.get(key):
            return False, "run.json 的 %s 与建账事件对不上" % key
    path = Path(run_dir) / "state.json"
    state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else replay_state(events, run["plan"])
    diff = ledger_vs_state(state, replay_state(events, run["plan"]))
    if diff:
        return False, "state.json 与账本对不上：%s" % diff
    return True, msg


def node_output_digest(node, run_dir):
    arts = []
    for rel in node["produces"]:
        p = Path(run_dir) / rel
        arts.append([rel, digest_path(p) if p.exists() else None])
    return sha256_text(canonical(arts))


def node_input_digest(node, plan_by_id, run_dir):
    deps = {}
    for d in node["depends_on"]:
        deps[d] = node_output_digest(plan_by_id[d], run_dir)
    return sha256_text(canonical(deps))


def confirm_nonce(run, input_digest):
    return sha256_text("confirm|" + run["demand_digest"] + "|" + input_digest)[:12]


def artifacts_present(run_dir, node):
    for rel in node["produces"]:
        p = Path(run_dir) / rel
        if not p.exists():
            return False
        if p.is_dir():
            if not any(x.is_file() for x in p.rglob("*")):
                return False
        elif p.stat().st_size == 0:
            return False
    return True


def deps_passed(node, state):
    return all(state["nodes"][d]["status"] == "passed" for d in node["depends_on"])


def barrier_ok(node, state, plan):
    return all(state["nodes"][n["id"]]["status"] == "passed"
               for n in plan if n["stage"] < node["stage"])


# ---------- 门禁 ----------

def run_verify(run_dir, node, demand_dir):
    """真跑 demand/verify-commands.json；返回 (passed, detail)。"""
    spec = Path(demand_dir) / "verify-commands.json"
    if not spec.exists():
        return False, {"reason": "缺 demand/verify-commands.json"}
    try:
        cmds = json.loads(spec.read_text(encoding="utf-8"))
    except ValueError as exc:
        return False, {"reason": "verify-commands.json 不是合法 JSON：%s" % exc}
    if not isinstance(cmds, list) or not cmds:
        return False, {"reason": "verify-commands.json 必须是非空数组"}
    results = []
    for i, item in enumerate(cmds, 1):
        if not isinstance(item, dict) or not item.get("cmd"):
            return False, {"reason": "verify-commands.json 第 %d 项缺 cmd" % i}
        cmd = item["cmd"]
        if isinstance(cmd, str):
            import shlex
            cmd = shlex.split(cmd)
        if not isinstance(cmd, list) or not cmd:
            return False, {"reason": "verify-commands.json 第 %d 项 cmd 必须是非空数组或字符串" % i}
        name = item.get("name") or "cmd%d" % i
        started = time.time()
        try:
            proc = subprocess.run(cmd, cwd=str(run_dir), capture_output=True, text=True,
                                  timeout=VERIFY_TIMEOUT)
            rc, tail = proc.returncode, (proc.stderr or proc.stdout or "").strip()[-300:]
        except FileNotFoundError:
            rc, tail = 127, "命令不存在：%s" % cmd[0]
        except subprocess.TimeoutExpired:
            rc, tail = 124, "超时（%ds）" % VERIFY_TIMEOUT
        results.append({"name": name, "argv": cmd, "exit_code": rc,
                        "duration_ms": int((time.time() - started) * 1000), "tail": tail})
    passed = all(r["exit_code"] == 0 for r in results)
    detail = {"node": node["id"], "passed": passed, "results": results}
    out = Path(run_dir) / node["produces"][0]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(detail, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if passed:
        return True, {"kind": "verify", "results": results}
    bad = [r["name"] for r in results if r["exit_code"] != 0]
    return False, {"kind": "verify", "reason": "验证命令未通过：%s" % ", ".join(bad), "results": results}


def check_review(run_dir, node, input_digest):
    """返回 (status, message)：status ∈ passed / failed / waiting。"""
    rel = node["produces"][0]
    path = Path(run_dir) / rel
    if not path.exists():
        return "waiting", "等独立审查回执 %s（subject_sha256=%s）" % (rel, input_digest)
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        return "failed", "审查回执不是合法 JSON：%s" % exc
    if not isinstance(rec, dict):
        return "failed", "审查回执顶层必须是对象"
    verdict = rec.get("verdict")
    if verdict not in VERDICTS:
        return "failed", "审查回执 verdict 非法：%r" % (verdict,)
    for field in ("reviewer", "session_id"):
        if not isinstance(rec.get(field), str) or not rec[field].strip():
            return "failed", "审查回执缺 %s（独立审查要能指到人和会话）" % field
    if rec.get("subject_sha256") != input_digest:
        return "failed", "同版摘要不符：回执 subject_sha256=%r，当前输入摘要=%s" % (
            rec.get("subject_sha256"), input_digest)
    if verdict == "REJECT":
        anchors = rec.get("anchors")
        if not isinstance(anchors, list) or not anchors:
            return "failed", "REJECT 没有锚点（无效否决）"
        return "failed", "审查 REJECT，锚点：%s" % "; ".join(str(a) for a in anchors)
    if verdict == "BLOCKED":
        return "failed", "审查 BLOCKED，转人处理"
    return "passed", "审查 %s 通过（reviewer=%s）" % (verdict, rec["reviewer"])


# ---------- 推进 ----------

def print_board(run, state):
    for node in run["plan"]:
        st = state["nodes"][node["id"]]
        print("  %-14s stage%d %-7s %s" % (node["id"], node["stage"], node["kind"], st["status"]))


def do_advance(run_dir, quiet=False):
    ok, msg = verify_all(run_dir)
    if not ok:
        print("账本/状态校验失败：%s" % msg)
        return 2
    run = load_run(run_dir)
    if not demand_intact(run_dir, run):
        print("需求快照被改过（demand 摘要与建档时对不上）：请重新建一个新的 run")
        return 2
    plan = run["plan"]
    plan_by = {n["id"]: n for n in plan}
    state = load_state(run_dir)
    events = read_events(run_dir)
    changed = True
    while changed:
        changed = False
        for node in plan:
            nid = node["id"]
            st = state["nodes"][nid]
            if st["status"] in ("passed", "failed"):
                continue
            if not deps_passed(node, state):
                continue
            if run["mode"] == "serial" and not barrier_ok(node, state, plan):
                continue
            kind = node["kind"]
            if kind == "work":
                if artifacts_present(run_dir, node):
                    st["status"] = "passed"
                    append_event(run_dir, events, "node_passed", nid,
                                 {"kind": "work", "output_digest": node_output_digest(node, run_dir)})
                    changed = True
            elif kind == "confirm":
                done = has_event(events, "confirmed", nid)
                if done:
                    if st["status"] != "passed":
                        st["status"] = "passed"
                        append_event(run_dir, events, "node_passed", nid,
                                     {"kind": "confirm", "by": done[-1]["data"].get("by")})
                        changed = True
                else:
                    # 每次都按当前上游产物重算：上游改过，确认码必须跟着变
                    ind = node_input_digest(node, plan_by, run_dir)
                    st["status"] = "waiting_confirmation"
                    st["input_digest"] = ind
                    st["nonce"] = confirm_nonce(run, ind)
            elif kind == "verify":
                ok, detail = run_verify(run_dir, node, Path(run_dir) / "demand")
                if ok:
                    st["status"] = "passed"
                    st.pop("reason", None)
                    append_event(run_dir, events, "node_passed", nid, detail)
                    changed = True
                else:
                    st["status"] = "failed"
                    st["reason"] = detail.get("reason", "验证未通过")
                    append_event(run_dir, events, "node_failed", nid, detail)
            elif kind == "review":
                ind = node_input_digest(node, plan_by, run_dir)
                result, msg = check_review(run_dir, node, ind)
                if result == "waiting":
                    st["status"] = "waiting_review"
                    st["subject_sha256"] = ind
                elif result == "passed":
                    st["status"] = "passed"
                    st.pop("reason", None)
                    append_event(run_dir, events, "node_passed", nid, {"kind": "review", "msg": msg})
                    changed = True
                else:
                    st["status"] = "failed"
                    st["reason"] = msg
                    append_event(run_dir, events, "node_failed", nid, {"kind": "review", "reason": msg})
    if state["nodes"][TERMINAL]["status"] == "passed" and not state.get("accepted"):
        state["accepted"] = True
        append_event(run_dir, events, "run_accepted", TERMINAL, {"mode": run["mode"]})
    save_state(run_dir, state)

    if not quiet:
        print("模式：%s（%s）" % (run["mode"], "-f serial" if run["mode"] == "serial" else "-x 全局"))
        print_board(run, state)
        for node in plan:
            st = state["nodes"][node["id"]]
            if st["status"] == "waiting_confirmation":
                print("等待确认：%s —— 确认码 %s（输入摘要 %s）"
                      % (node["id"], st["nonce"], st["input_digest"]))
                print("  放行：workflow_lite.py confirm --run-dir %s --by <你的名字> --nonce %s"
                      % (run_dir, st["nonce"]))
            elif st["status"] == "waiting_review":
                print("等待审查：%s —— 写 %s，subject_sha256 必须等于 %s"
                      % (node["id"], node["produces"][0], st["subject_sha256"]))
            elif st["status"] == "failed":
                print("失败：%s —— %s" % (node["id"], st.get("reason", "")))
        if state.get("accepted"):
            print("已收口：全部节点通过，终端节点 %s PASS" % TERMINAL)
    if state.get("accepted"):
        return 0
    if any(state["nodes"][n["id"]]["status"] == "failed" for n in plan):
        return 1
    return 10


# ---------- 子命令 ----------

def cmd_begin(args):
    run_dir = Path(args.run_dir)
    demand = Path(args.demand)
    if not demand.is_dir():
        print("需求目录不存在：%s" % demand)
        return 2
    picks = []
    if args.f:
        picks.append("serial")
    if args.x:
        picks.append("x")
    if args.mode:
        picks.append(args.mode)
    if len(set(picks)) > 1:
        print("MODE_CONFLICT：-f / -x / --mode 只能选一个")
        return 2
    mode = picks[0] if picks else "serial"
    if mode not in ("serial", "x"):
        print("模式只能是 serial 或 x，收到：%s" % mode)
        return 2

    run_dir.mkdir(parents=True, exist_ok=True)
    snapshot = run_dir / "demand"
    snap_digest = digest_dir(demand)
    run_file = run_dir / "run.json"
    if run_file.exists():
        old = load_run(run_dir)
        if old.get("mode") != mode:
            print("MODE_MISMATCH：这个 run 已冻结为 %s，不能换成 %s（换档要新建 run）"
                  % (old.get("mode"), mode))
            return 2
        if old.get("demand_digest") != snap_digest:
            print("RUN_EXISTS：这个 run 已经建好了，但需求内容变了（请新建 run）")
            return 2
        print("RUN_EXISTS：这个 run 已经建好了（同模式、同需求，幂等）")
        return 0

    import shutil
    shutil.copytree(demand, snapshot, dirs_exist_ok=True)
    run = {
        "schema": SCHEMA, "mode": mode, "plan": PLAN,
        "plan_digest": sha256_text(canonical(PLAN)),
        "demand_digest": snap_digest,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    run_file.write_text(json.dumps(run, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    state = {"schema": SCHEMA, "accepted": False,
             "nodes": {n["id"]: {"status": "pending", "attempts": 1} for n in PLAN}}
    save_state(run_dir, state)
    events = []
    append_event(run_dir, events, "run_began", "",
                 {"mode": mode, "demand_digest": snap_digest, "plan_digest": run["plan_digest"]})
    print("BEGIN OK mode=%s run_dir=%s" % (mode, run_dir))
    print("需求快照已放进 %s（digest=%s）" % (snapshot, snap_digest[:16]))
    print("下一步：workflow_lite.py advance --run-dir %s" % run_dir)
    return 0


def cmd_advance(args):
    with locked(args.run_dir):
        return do_advance(args.run_dir)


def cmd_status(args):
    run = load_run(args.run_dir)
    state = load_state(args.run_dir)
    print("模式：%s（%s）" % (run["mode"], "-f serial" if run["mode"] == "serial" else "-x 全局"))
    print_board(run, state)
    for node in run["plan"]:
        st = state["nodes"][node["id"]]
        if st["status"] == "waiting_confirmation":
            print("等待确认：%s 确认码 %s" % (node["id"], st.get("nonce")))
        if st["status"] == "waiting_review":
            print("等待审查：%s 需要 %s，subject_sha256=%s"
                  % (node["id"], node["produces"][0], st.get("subject_sha256")))
    ok, msg = verify_all(args.run_dir)
    print("账本与状态：%s %s" % ("VERIFY OK" if ok else "VERIFY FAIL", msg))
    if state.get("accepted"):
        print("已收口")
    return 0 if ok else 1


def cmd_confirm(args):
    with locked(args.run_dir):
        run = load_run(args.run_dir)
        state = load_state(args.run_dir)
        events = read_events(args.run_dir)
        plan_by = {n["id"]: n for n in run["plan"]}
        node = plan_by.get(args.node)
        if node is None or node["kind"] != "confirm":
            print("找不到确认节点：%s" % args.node)
            return 2
        nid = node["id"]
        ok, msg = verify_all(args.run_dir)
        if not ok:
            print("账本/状态校验失败：%s" % msg)
            return 1
        if has_event(events, "confirmed", nid):
            print("确认码已用过：%s 已经确认过，一次性确认码不能复用" % nid)
            return 1
        if not args.by.strip():
            print("--by 不能为空")
            return 2
        if not demand_intact(args.run_dir, run):
            print("需求快照被改过（demand 摘要与建档时对不上）：确认被拒")
            return 1
        if not deps_passed(node, state):
            print("确认门还没到：%s 的前置节点还没全部通过（先补齐上游产物并 advance）" % nid)
            return 1
        st = state["nodes"][nid]
        ind = node_input_digest(node, plan_by, args.run_dir)
        if st.get("status") != "waiting_confirmation" or st.get("input_digest") != ind:
            print("先跑一次 advance：确认码还没算出来，或上游产物变过、确认码需要刷新")
            return 1
        expected = confirm_nonce(run, ind)
        if args.nonce != expected:
            print("确认码不对：请对照 status / advance 显示的当前确认码")
            return 1
        append_event(args.run_dir, events, "confirmed", nid,
                     {"by": args.by.strip(), "nonce": expected, "input_digest": ind})
        print("已确认：%s by %s" % (nid, args.by.strip()))
    return do_advance(args.run_dir)


def cmd_retry(args):
    with locked(args.run_dir):
        ok, msg = verify_all(args.run_dir)
        if not ok:
            print("账本/状态校验失败：%s" % msg)
            return 1
        state = load_state(args.run_dir)
        st = state["nodes"].get(args.node)
        if st is None:
            print("没有这个节点：%s" % args.node)
            return 2
        if st["status"] != "failed":
            print("只有 failed 节点可以重试（当前 %s=%s）" % (args.node, st["status"]))
            return 1
        if st["attempts"] >= MAX_ATTEMPTS:
            print("%s 已用满 %d 次尝试：转人处理（BLOCKED）" % (args.node, MAX_ATTEMPTS))
            return 1
        st["attempts"] += 1
        st["status"] = "pending"
        st.pop("reason", None)
        events = read_events(args.run_dir)
        append_event(args.run_dir, events, "node_retried", args.node, {"attempt": st["attempts"]})
        save_state(args.run_dir, state)
        print("已重置 %s（第 %d 次尝试）：重新跑 advance" % (args.node, st["attempts"]))
        return 0


def cmd_verify(args):
    ok, msg = verify_all(args.run_dir)
    print(("VERIFY OK " if ok else "VERIFY FAIL ") + msg)
    return 0 if ok else 1


def build_parser():
    parser = argparse.ArgumentParser(description="HT 家族 V2 · workflow lite 公开核心版")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("begin", help="建档：冻结模式、计划、需求快照")
    p.add_argument("--run-dir", required=True)
    p.add_argument("--demand", required=True, help="需求目录（会快照到 <run-dir>/demand/）")
    p.add_argument("-f", action="store_true", help="serial：四阶段之间设屏障（默认）")
    p.add_argument("-x", action="store_true", help="x：不设阶段屏障，按工件依赖全局调度")
    p.add_argument("--mode", choices=("serial", "x"), help="同 -f / -x")
    p.set_defaults(func=cmd_begin)

    p = sub.add_parser("advance", help="推进可执行节点")
    p.add_argument("--run-dir", required=True)
    p.set_defaults(func=cmd_advance)

    p = sub.add_parser("status", help="看状态")
    p.add_argument("--run-dir", required=True)
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("confirm", help="人工确认（一次性确认码）")
    p.add_argument("--run-dir", required=True)
    p.add_argument("--by", required=True)
    p.add_argument("--nonce", required=True)
    p.add_argument("--node", default="user-confirm")
    p.set_defaults(func=cmd_confirm)

    p = sub.add_parser("retry", help="失败节点重试")
    p.add_argument("--run-dir", required=True)
    p.add_argument("--node", required=True)
    p.set_defaults(func=cmd_retry)

    p = sub.add_parser("verify", help="重算事件链")
    p.add_argument("--run-dir", required=True)
    p.set_defaults(func=cmd_verify)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

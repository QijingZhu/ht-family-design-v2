#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""workflow_lite.py 公开核心版自测：只依赖 python3 标准库。

跑法：python3 -m unittest discover -s tests -v
"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "skills" / "ht-shared-v2" / "scripts" / "workflow_lite.py"


def run_cli(*args):
    proc = subprocess.run([sys.executable, str(SCRIPT), *map(str, args)],
                          capture_output=True, text=True)
    return proc.returncode, proc.stdout + proc.stderr


def write(run_dir, rel, text="内容\n"):
    p = Path(run_dir) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def state_of(run_dir):
    return json.loads((Path(run_dir) / "state.json").read_text(encoding="utf-8"))


def make_demand(tmp, commands):
    d = Path(tmp) / "demand"
    d.mkdir(parents=True, exist_ok=True)
    (d / "verify-commands.json").write_text(
        json.dumps(commands, ensure_ascii=False), encoding="utf-8")
    return d


OK_CMD = {"name": "code-exists", "cmd": [sys.executable, "-c",
          "import pathlib; assert pathlib.Path('code/main.py').exists()"]}
FAIL_CMD = {"name": "always-fail", "cmd": [sys.executable, "-c", "import sys; sys.exit(3)"]}


def begin(tmp, mode_args=("-f",)):
    demand = make_demand(tmp, [OK_CMD])
    run_dir = Path(tmp) / "run"
    rc, out = run_cli("begin", "--run-dir", run_dir, "--demand", demand, *mode_args)
    assert rc == 0, out
    return run_dir, demand


def pass_stage1_to_confirm(run_dir):
    for rel in ("requirements/scope.md", "requirements/lens.md", "requirements/aligned.md"):
        write(run_dir, rel)
    rc, out = run_cli("advance", "--run-dir", run_dir)
    assert rc == 10 and "waiting_confirmation" in out, out
    st = state_of(run_dir)["nodes"]["user-confirm"]
    return st["nonce"]


def pass_design(run_dir, nonce):
    rc, out = run_cli("confirm", "--run-dir", run_dir, "--by", "测试人", "--nonce", nonce)
    assert rc == 10, out
    write(run_dir, "design/design.md")
    rc, out = run_cli("advance", "--run-dir", run_dir)
    assert rc == 10 and "waiting_review" in out, out
    sha = state_of(run_dir)["nodes"]["design-review"]["subject_sha256"]
    write(run_dir, "review/design-review.json", json.dumps({
        "verdict": "PASS_WITH_NOTE", "reviewer": "reviewer-a",
        "session_id": "s-design-1", "subject_sha256": sha, "notes": ["小注"]}))
    rc, out = run_cli("advance", "--run-dir", run_dir)
    assert rc == 10 and "design-freeze" in out and "pending" in out, out
    write(run_dir, "design/frozen.md")


class ModeTests(unittest.TestCase):
    def test_mode_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            demand = make_demand(tmp, [OK_CMD])
            rc, out = run_cli("begin", "--run-dir", Path(tmp) / "run", "--demand", demand, "-f", "-x")
            self.assertEqual(rc, 2)
            self.assertIn("MODE_CONFLICT", out)

    def test_mode_frozen_and_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, demand = begin(tmp, ("-f",))
            # 同模式同需求：幂等成功
            rc, out = run_cli("begin", "--run-dir", run_dir, "--demand", demand, "-f")
            self.assertEqual(rc, 0)
            self.assertIn("RUN_EXISTS", out)
            # 换档：拒绝
            rc, out = run_cli("begin", "--run-dir", run_dir, "--demand", demand, "-x")
            self.assertEqual(rc, 2)
            self.assertIn("MODE_MISMATCH", out)
            # 需求内容变了：拒绝
            (demand / "extra.md").write_text("新加的\n", encoding="utf-8")
            rc, out = run_cli("begin", "--run-dir", run_dir, "--demand", demand, "-f")
            self.assertEqual(rc, 2)
            self.assertIn("RUN_EXISTS", out)

    def test_default_mode_is_serial(self):
        with tempfile.TemporaryDirectory() as tmp:
            demand = make_demand(tmp, [OK_CMD])
            run_dir = Path(tmp) / "run"
            rc, out = run_cli("begin", "--run-dir", run_dir, "--demand", demand)
            self.assertEqual(rc, 0)
            run = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(run["mode"], "serial")


class GateTests(unittest.TestCase):
    def test_confirm_blocked_before_upstream_ready(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, _ = begin(tmp)
            # 上游产物还没写、也没 advance：即使自己按公式算出确认码也不行
            rc, out = run_cli("advance", "--run-dir", run_dir)
            self.assertEqual(rc, 10, out)
            rc, out = run_cli("confirm", "--run-dir", run_dir, "--by", "测试人", "--nonce", "123456")
            self.assertEqual(rc, 1, out)
            self.assertIn("确认门还没到", out)
            self.assertEqual(state_of(run_dir)["nodes"]["user-confirm"]["status"], "pending")

    def test_confirm_nonce_wrong_and_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, _ = begin(tmp)
            nonce = pass_stage1_to_confirm(run_dir)
            rc, out = run_cli("confirm", "--run-dir", run_dir, "--by", "测试人", "--nonce", "000000")
            self.assertEqual(rc, 1)
            self.assertIn("确认码不对", out)
            rc, out = run_cli("confirm", "--run-dir", run_dir, "--by", "测试人", "--nonce", nonce)
            self.assertEqual(rc, 10, out)
            # 一次性：再用同一个确认码不行
            rc, out = run_cli("confirm", "--run-dir", run_dir, "--by", "测试人", "--nonce", nonce)
            self.assertEqual(rc, 1)
            self.assertIn("已用过", out)

    def test_confirm_nonce_changes_when_upstream_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, _ = begin(tmp)
            nonce = pass_stage1_to_confirm(run_dir)
            old = write(run_dir, "requirements/aligned.md", "改过的对齐稿\n")
            rc, out = run_cli("advance", "--run-dir", run_dir)
            self.assertEqual(rc, 10, out)
            new_nonce = state_of(run_dir)["nodes"]["user-confirm"]["nonce"]
            self.assertNotEqual(nonce, new_nonce)
            rc, out = run_cli("confirm", "--run-dir", run_dir, "--by", "测试人", "--nonce", nonce)
            self.assertEqual(rc, 1)
            self.assertIn("确认码不对", out)
            self.assertTrue(old.exists())

    def test_review_receipt_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, _ = begin(tmp)
            nonce = pass_stage1_to_confirm(run_dir)
            rc, out = run_cli("confirm", "--run-dir", run_dir, "--by", "测试人", "--nonce", nonce)
            self.assertEqual(rc, 10, out)
            write(run_dir, "design/design.md")
            rc, out = run_cli("advance", "--run-dir", run_dir)
            self.assertEqual(rc, 10)
            sha = state_of(run_dir)["nodes"]["design-review"]["subject_sha256"]

            # 回执没写：等待
            self.assertEqual(state_of(run_dir)["nodes"]["design-review"]["status"], "waiting_review")

            # 摘要不符：失败
            write(run_dir, "review/design-review.json", json.dumps({
                "verdict": "PASS", "reviewer": "r", "session_id": "s", "subject_sha256": "deadbeef"}))
            rc, out = run_cli("advance", "--run-dir", run_dir)
            self.assertEqual(rc, 1)
            self.assertIn("同版摘要不符", out)
            rc, _ = run_cli("retry", "--run-dir", run_dir, "--node", "design-review")
            self.assertEqual(rc, 0)

            # REJECT 没锚点：无效否决
            write(run_dir, "review/design-review.json", json.dumps({
                "verdict": "REJECT", "reviewer": "r", "session_id": "s", "subject_sha256": sha}))
            rc, out = run_cli("advance", "--run-dir", run_dir)
            self.assertEqual(rc, 1)
            self.assertIn("没有锚点", out)
            rc, out = run_cli("retry", "--run-dir", run_dir, "--node", "design-review")
            self.assertEqual(rc, 1)
            self.assertIn("已用满", out)

    def test_verify_fail_then_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            demand = make_demand(tmp, [FAIL_CMD])
            run_dir = Path(tmp) / "run"
            rc, out = run_cli("begin", "--run-dir", run_dir, "--demand", demand, "-f")
            self.assertEqual(rc, 0, out)
            nonce = pass_stage1_to_confirm(run_dir)
            pass_design(run_dir, nonce)
            write(run_dir, "code/main.py", "print('hi')\n")
            write(run_dir, "code-style/report.md", "风格 OK\n")
            rc, out = run_cli("advance", "--run-dir", run_dir)
            self.assertEqual(rc, 1, out)
            self.assertIn("always-fail", out)
            self.assertEqual(state_of(run_dir)["nodes"]["verify"]["status"], "failed")
            # 重试一次
            rc, out = run_cli("retry", "--run-dir", run_dir, "--node", "verify")
            self.assertEqual(rc, 0, out)
            rc, out = run_cli("advance", "--run-dir", run_dir)
            self.assertEqual(rc, 1, out)
            # 第二次失败后不能再重试
            rc, out = run_cli("retry", "--run-dir", run_dir, "--node", "verify")
            self.assertEqual(rc, 1)
            self.assertIn("已用满", out)

    def test_verify_requires_command_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            demand = Path(tmp) / "demand"
            demand.mkdir()
            run_dir = Path(tmp) / "run"
            rc, out = run_cli("begin", "--run-dir", run_dir, "--demand", demand, "-f")
            self.assertEqual(rc, 0, out)
            nonce = pass_stage1_to_confirm(run_dir)
            pass_design(run_dir, nonce)
            write(run_dir, "code/main.py", "print('hi')\n")
            write(run_dir, "code-style/report.md", "风格 OK\n")
            rc, out = run_cli("advance", "--run-dir", run_dir)
            self.assertEqual(rc, 1, out)
            self.assertIn("verify-commands.json", out)


class ModeDifferenceTests(unittest.TestCase):
    def _to_code_done(self, run_dir):
        nonce = pass_stage1_to_confirm(run_dir)
        pass_design(run_dir, nonce)
        write(run_dir, "code/main.py", "print('hi')\n")
        rc, out = run_cli("advance", "--run-dir", run_dir)
        self.assertEqual(rc, 10, out)
        return out

    def test_x_runs_verify_before_stage3_finishes_serial_waits(self):
        for mode, expect_verify in (("-f", "pending"), ("-x", "passed")):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                run_dir, _ = begin(tmp, (mode,))
                out = self._to_code_done(run_dir)
                st = state_of(run_dir)["nodes"]
                self.assertEqual(st["code"]["status"], "passed")
                self.assertEqual(st["code-style"]["status"], "pending")
                self.assertEqual(st["verify"]["status"], expect_verify, out)
                if expect_verify == "passed":
                    self.assertTrue((run_dir / "verification" / "verify.json").exists())

    def test_full_run_to_accepted(self):
        for mode in ("-f", "-x"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                run_dir, _ = begin(tmp, (mode,))
                nonce = pass_stage1_to_confirm(run_dir)
                pass_design(run_dir, nonce)
                write(run_dir, "code/main.py", "print('hi')\n")
                write(run_dir, "code-style/report.md", "风格 OK\n")
                rc, out = run_cli("advance", "--run-dir", run_dir)
                self.assertEqual(rc, 10, out)
                sha = state_of(run_dir)["nodes"]["final-review"]["subject_sha256"]
                write(run_dir, "review/final-review.json", json.dumps({
                    "verdict": "PASS", "reviewer": "reviewer-b",
                    "session_id": "s-final-1", "subject_sha256": sha}))
                rc, out = run_cli("advance", "--run-dir", run_dir)
                self.assertEqual(rc, 0, out)
                self.assertIn("已收口", out)
                st = state_of(run_dir)
                self.assertTrue(st["accepted"])
                self.assertTrue(all(v["status"] == "passed" for v in st["nodes"].values()))
                # 收口后再 advance 不会再变
                rc, out = run_cli("advance", "--run-dir", run_dir)
                self.assertEqual(rc, 0)
                self.assertEqual(out.count("已收口："), 1)
                rc, out = run_cli("verify", "--run-dir", run_dir)
                self.assertEqual(rc, 0, out)

    def test_final_review_binds_code_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, _ = begin(tmp)
            nonce = pass_stage1_to_confirm(run_dir)
            pass_design(run_dir, nonce)
            write(run_dir, "code/main.py", "print('hi')\n")
            write(run_dir, "code-style/report.md", "风格 OK\n")
            rc, out = run_cli("advance", "--run-dir", run_dir)
            self.assertEqual(rc, 10, out)
            sha = state_of(run_dir)["nodes"]["final-review"]["subject_sha256"]
            # 审查等待期间把代码改了：旧摘要的回执必须失配
            write(run_dir, "code/main.py", "print('TAMPERED')\n")
            write(run_dir, "review/final-review.json", json.dumps({
                "verdict": "PASS", "reviewer": "r", "session_id": "s", "subject_sha256": sha}))
            rc, out = run_cli("advance", "--run-dir", run_dir)
            self.assertEqual(rc, 1, out)
            self.assertIn("同版摘要不符", out)
            self.assertFalse(state_of(run_dir)["accepted"])

    def test_demand_snapshot_tamper_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, _ = begin(tmp)
            (run_dir / "demand" / "verify-commands.json").write_text(
                json.dumps([{"name": "always-pass", "cmd": [sys.executable, "-c", "pass"]}]),
                encoding="utf-8")
            rc, out = run_cli("advance", "--run-dir", run_dir)
            self.assertEqual(rc, 2, out)
            self.assertIn("需求快照被改过", out)


class LedgerTests(unittest.TestCase):
    def test_verify_chain_ok_and_tamper_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, _ = begin(tmp)
            rc, out = run_cli("verify", "--run-dir", run_dir)
            self.assertEqual(rc, 0, out)
            self.assertIn("VERIFY OK", out)

            ledger = run_dir / "events.jsonl"
            lines = ledger.read_text(encoding="utf-8").splitlines()
            ev = json.loads(lines[0])
            ev["data"]["mode"] = "x"
            lines[0] = json.dumps(ev, ensure_ascii=False, sort_keys=True)
            ledger.write_text("\n".join(lines) + "\n", encoding="utf-8")
            rc, out = run_cli("verify", "--run-dir", run_dir)
            self.assertEqual(rc, 1, out)
            self.assertIn("VERIFY FAIL", out)
            self.assertIn("hash 对不上", out)

            # status 里的账本一行也要报失败
            rc, out = run_cli("status", "--run-dir", run_dir)
            self.assertEqual(rc, 1)
            self.assertIn("VERIFY FAIL", out)

    def test_state_rebuilt_from_ledger_and_tamper_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, _ = begin(tmp)
            nonce = pass_stage1_to_confirm(run_dir)
            # state.json 删掉：advance 按账本重建，确认码能重新算出来
            (run_dir / "state.json").unlink()
            rc, out = run_cli("advance", "--run-dir", run_dir)
            self.assertEqual(rc, 10, out)
            st = state_of(run_dir)
            self.assertEqual(st["nodes"]["align"]["status"], "passed")
            self.assertEqual(st["nodes"]["user-confirm"]["nonce"], nonce)
            rc, out = run_cli("verify", "--run-dir", run_dir)
            self.assertEqual(rc, 0, out)
            # 手改 state.json 把没通过的节点写成 passed：verify 必须报不一致
            st["nodes"]["code"]["status"] = "passed"
            (run_dir / "state.json").write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
            rc, out = run_cli("verify", "--run-dir", run_dir)
            self.assertEqual(rc, 1, out)
            self.assertIn("state.json 与账本对不上", out)
            # 手改 run.json 的 mode：verify 也要报
            (run_dir / "state.json").write_text(json.dumps({
                "schema": "ht-workflow-lite-public/v1", "accepted": False,
                "nodes": st["nodes"]}, ensure_ascii=False), encoding="utf-8")
            run = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
            run["mode"] = "x"
            (run_dir / "run.json").write_text(json.dumps(run, ensure_ascii=False), encoding="utf-8")
            rc, out = run_cli("verify", "--run-dir", run_dir)
            self.assertEqual(rc, 1, out)
            self.assertIn("run.json 的 mode 与建账事件对不上", out)

    def test_advance_refuses_tampered_state_and_run_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, _ = begin(tmp)
            pass_stage1_to_confirm(run_dir)
            # 手改 state.json 把终端节点写成 passed：advance 必须拒，不能照 state 判收口
            st = state_of(run_dir)
            st["nodes"]["final-review"]["status"] = "passed"
            (run_dir / "state.json").write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
            rc, out = run_cli("advance", "--run-dir", run_dir)
            self.assertEqual(rc, 2, out)
            self.assertIn("账本/状态校验失败", out)
            # 删掉被改的 state.json：advance 按账本重建，恢复正常
            (run_dir / "state.json").unlink()
            rc, out = run_cli("advance", "--run-dir", run_dir)
            self.assertEqual(rc, 10, out)
            # 改 run.json 的 mode
            run = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
            run["mode"] = "x"
            (run_dir / "run.json").write_text(json.dumps(run, ensure_ascii=False), encoding="utf-8")
            rc, out = run_cli("advance", "--run-dir", run_dir)
            self.assertEqual(rc, 2, out)
            self.assertIn("mode 与建账事件对不上", out)
            # 同时改 run.json 的 demand_digest
            run["mode"] = "serial"
            run["demand_digest"] = "0" * 64
            (run_dir / "run.json").write_text(json.dumps(run, ensure_ascii=False), encoding="utf-8")
            rc, out = run_cli("advance", "--run-dir", run_dir)
            self.assertEqual(rc, 2, out)
            self.assertIn("demand_digest 与建账事件对不上", out)

    def test_plan_tamper_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, _ = begin(tmp)
            pass_stage1_to_confirm(run_dir)
            # 把确认节点改成普通工作节点：旧版会直接判通过（门被绕开且 verify 全绿）
            run = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
            for node in run["plan"]:
                if node["id"] == "user-confirm":
                    node["kind"] = "work"
            (run_dir / "run.json").write_text(json.dumps(run, ensure_ascii=False), encoding="utf-8")
            rc, out = run_cli("advance", "--run-dir", run_dir)
            self.assertEqual(rc, 2, out)
            self.assertIn("plan 内容与 plan_digest 对不上", out)
            rc, out = run_cli("verify", "--run-dir", run_dir)
            self.assertEqual(rc, 1, out)
            self.assertIn("VERIFY FAIL", out)
            rc, out = run_cli("status", "--run-dir", run_dir)
            self.assertEqual(rc, 1, out)
            self.assertIn("VERIFY FAIL", out)

    def test_confirm_and_retry_refuse_tampered_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, _ = begin(tmp)
            nonce = pass_stage1_to_confirm(run_dir)
            st = state_of(run_dir)
            st["nodes"]["req-scope"]["status"] = "failed"
            (run_dir / "state.json").write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
            rc, out = run_cli("confirm", "--run-dir", run_dir, "--by", "测试人", "--nonce", nonce)
            self.assertEqual(rc, 1, out)
            self.assertIn("账本/状态校验失败", out)
            (run_dir / "state.json").unlink()
            rc, out = run_cli("advance", "--run-dir", run_dir)
            self.assertEqual(rc, 10, out)
            rc, out = run_cli("confirm", "--run-dir", run_dir, "--by", "测试人", "--nonce", nonce)
            self.assertEqual(rc, 10, out)
            # 手改 attempts
            st = state_of(run_dir)
            st["nodes"]["design-core"]["attempts"] = 9
            (run_dir / "state.json").write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
            rc, out = run_cli("retry", "--run-dir", run_dir, "--node", "design-core")
            self.assertEqual(rc, 1, out)
            self.assertIn("账本/状态校验失败", out)

    def test_events_are_append_only_hash_chained(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir, _ = begin(tmp)
            nonce = pass_stage1_to_confirm(run_dir)
            run_cli("confirm", "--run-dir", run_dir, "--by", "测试人", "--nonce", nonce)
            events = [json.loads(x) for x in
                      (run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()]
            kinds = [e["event"] for e in events]
            self.assertEqual(kinds[0], "run_began")
            self.assertIn("confirmed", kinds)
            for prev, cur in zip(events, events[1:]):
                self.assertEqual(cur["prev"], prev["hash"])
            seqs = [e["seq"] for e in events]
            self.assertEqual(seqs, list(range(1, len(events) + 1)))
            rc, out = run_cli("verify", "--run-dir", run_dir)
            self.assertEqual(rc, 0, out)


if __name__ == "__main__":
    unittest.main()

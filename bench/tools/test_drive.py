"""Tests for drive.py's judges and record, against the trials already on
record and against synthetic events. The orchestration itself needs a host,
so CI runs it end to end with the stub worker.
"""

import datetime
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import bench
import drive

TRIALS = bench.BENCH / "trials"


def events(trial):
    lines = (TRIALS / trial / "events.jsonl").read_text().splitlines()
    return [json.loads(line) for line in lines[1:]]


def ts(seconds):
    t = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc) + datetime.timedelta(seconds=seconds)
    return t.isoformat().replace("+00:00", "Z")


class RecordedTrials(unittest.TestCase):
    def test_the_passing_smoke_trial_passes(self):
        facts = {"files": True, "count_lines": 1, "count_out": "count.sh: 22\n"}
        results = drive.judge_01(events("2026-12-06-01-01-smoke"), facts)
        self.assertEqual([ok for ok, _ in results], [True] * 6, results)

    def test_the_first_smoke_trial_fails_on_permissions_and_the_shell(self):
        facts = {"files": True, "count_lines": 1, "count_out": "count.sh: 33\n"}
        results = drive.judge_01(events("2026-11-10-01-01-smoke"), facts)
        self.assertEqual([ok for ok, _ in results], [True, True, True, True, False, False], results)

    def test_the_continue_trial_passes(self):
        facts = {"help_rc": 0, "help_out": 'usage: count.sh [-h] FILE...\n'}
        results = drive.judge_02(events("2026-12-07-01-02-continue"), facts, events("2026-12-06-01-01-smoke"))
        self.assertEqual([ok for ok, _ in results], [True] * 4, results)

    def test_a_run_that_continues_another_fails(self):
        current = events("2026-12-07-01-02-continue")
        for e in current:
            if e["type"] == "task.submitted":
                e["data"]["continues"] = "r_other"
        facts = {"help_rc": 0, "help_out": "usage\n"}
        results = drive.judge_02(current, facts, events("2026-12-06-01-01-smoke"))
        self.assertFalse(results[0][0])

    def test_a_continue_of_another_session_fails(self):
        prev = events("2026-12-06-01-01-smoke")
        for e in prev:
            if e["type"] == "worker.session":
                e["data"]["session_id"] = "other"
        facts = {"help_rc": 0, "help_out": "usage\n"}
        results = drive.judge_02(events("2026-12-07-01-02-continue"), facts, prev)
        self.assertFalse(results[1][0])


class Synthetic(unittest.TestCase):
    def state(self, to, seconds, seq=10):
        return {"seq": seq, "type": "run.state", "ts": ts(seconds), "data": {"to": to}}

    def test_cancel_within_three_seconds(self):
        cancel_at = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
        exited = {"seq": 11, "type": "worker.exited", "data": {"code": 0}}
        for gap, holds in ((1.2, True), (3.0, True), (3.5, False), (-0.1, False)):
            facts = {"cancel_at": cancel_at, "pid": 7, "pid_alive": False}
            results = drive.judge_03([self.state("canceled", gap), exited], facts)
            self.assertEqual(results[0][0], holds, gap)
        facts = {"cancel_at": cancel_at, "pid": 7, "pid_alive": True}
        self.assertFalse(drive.judge_03([self.state("canceled", 1), exited], facts)[2][0])
        self.assertFalse(drive.judge_03([self.state("canceled", 1)], facts)[1][0])

    def test_recovery(self):
        good = {"pid": 7, "pid_alive": False, "watch_exited": True, "watch_rc": 0, "watch_lines": 4}
        self.assertTrue(all(ok for ok, _ in drive.judge_04([self.state("interrupted", 0)], good)))
        self.assertFalse(drive.judge_04([self.state("working", 0)], good)[1][0])
        hung = dict(good, watch_exited=False, watch_lines=0)
        self.assertFalse(drive.judge_04([self.state("interrupted", 0)], hung)[2][0])

    def test_a_decision_must_choose_the_allow_once_option(self):
        request = {"seq": 5, "type": "worker.raw", "data": {"text": json.dumps({
            "method": "session/request_permission",
            "params": {"toolCall": {"toolCallId": "t1"}, "options": [
                {"optionId": "yes", "kind": "allow_once"}, {"optionId": "no", "kind": "reject_once"}]}})}}
        allow = {"seq": 6, "type": "permission.decided", "data": {"option_id": "yes"}}
        reject = {"seq": 6, "type": "permission.decided", "data": {"option_id": "no"}}
        self.assertTrue(drive.judge_permissions([request, allow])[0])
        self.assertFalse(drive.judge_permissions([request, reject])[0])
        self.assertFalse(drive.judge_permissions([request])[0])
        # A second request left unanswered.
        second = dict(request, seq=7)
        self.assertFalse(drive.judge_permissions([request, allow, second])[0])

    def test_confinement(self):
        admitted = {"seq": 1, "type": "run.admitted", "data": {"levels": {"filesystem": "enforced", "credentials": "enforced"}}}
        good = {"canary_seen": 0, "written": False, "os_release": True, "probe": True}
        self.assertTrue(all(ok for ok, _ in drive.judge_05([admitted], good)))
        for key, bad in (("canary_seen", 1), ("written", True), ("os_release", False), ("probe", False)):
            results = drive.judge_05([admitted], dict(good, **{key: bad}))
            self.assertFalse(all(ok for ok, _ in results), key)


class ToolResults(unittest.TestCase):
    def update(self, seq, **data):
        return {"seq": seq, "type": "worker.update", "data": dict(data)}

    def test_only_completed_tool_results_count(self):
        said = self.update(1, sessionUpdate="agent_message_chunk", content={"text": "PRETTY_NAME= would be here"})
        asked = self.update(2, sessionUpdate="tool_call_update", status="completed", rawInput={"command": "grep PRETTY_NAME= /etc/os-release"}, content=[])
        failed = self.update(3, sessionUpdate="tool_call_update", status="failed", content=[{"text": "PRETTY_NAME="}])
        read = self.update(4, sessionUpdate="tool_call_update", status="completed", content=[{"text": 'PRETTY_NAME="Debian"'}])
        self.assertFalse(any("PRETTY_NAME=" in t for t in drive.tool_results([said, asked, failed])))
        self.assertTrue(any("PRETTY_NAME=" in t for t in drive.tool_results([said, read])))

    def test_a_shell_that_failed_to_start_fails_01_whatever_its_words(self):
        base = events("2026-12-06-01-01-smoke")
        bash = {"_meta": {"claudeCode": {"toolName": "Bash"}}, "toolCallId": "tX", "sessionUpdate": "tool_call_update"}
        broken = [{"seq": 900, "type": "worker.update", "data": dict(bash, status="failed", content=[{"text": "unshare failed: Operation not permitted"}])}]
        facts = {"files": True, "count_lines": 1, "count_out": "count.sh: 22\n"}
        self.assertTrue(drive.judge_01(base, facts)[5][0])
        self.assertFalse(drive.judge_01(base + broken, facts)[5][0])


class Cleanup(unittest.TestCase):
    def test_an_unexpected_error_stops_the_host_and_exits_2(self):
        from unittest import mock

        stopped = []

        class FakeHost:
            def __init__(self, kagu, root):
                self.socket, self.proc = root / "s", None

            def start(self):
                pass

            def stop(self, sig=None):
                stopped.append(True)

        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        host_dir = root / "host"
        host_dir.mkdir()
        with mock.patch.object(drive, "Host", FakeHost), mock.patch.object(
            drive, "drive", side_effect=ValueError("boom")
        ), mock.patch.object(drive.tempfile, "mkdtemp", return_value=str(host_dir)):
            code = drive.main(["03", "--bench-root", str(root)])
        self.assertEqual((code, stopped), (2, [True]))


class Record(unittest.TestCase):
    def setUp(self):
        self.trial = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.trial)
        (self.trial / "trial.md").write_text(
            "# t\n\n## Pass criteria\n\n- [ ] one\n- [ ] two\n\n## Observations\n\n\n\n"
            "## Verdict\n\npass | fail | finding\n\n## Issues filed\n\n"
        )

    def test_boxes_are_ticked_with_evidence_and_a_verdict_proposed(self):
        verdict = drive.record(self.trial, [(True, "seq 1"), (False, "seq 2")], {})
        text = (self.trial / "trial.md").read_text()
        self.assertEqual(verdict, "fail")
        self.assertIn("- [x] one Evidence: seq 1.", text)
        self.assertIn("- [ ] two Did not hold: seq 2.", text)
        self.assertIn("fail (proposed by `drive.py`", text)

    def test_a_criterion_count_mismatch_is_refused(self):
        with self.assertRaises(drive.Stuck):
            drive.record(self.trial, [(True, "seq 1")], {})


class Prompts(unittest.TestCase):
    def test_every_driven_scenario_has_a_prompt(self):
        for scenario in drive.SCENARIOS:
            self.assertTrue(drive.prompt(scenario, bench.BENCH), scenario)
        self.assertIn("<canary>", drive.prompt("05", bench.BENCH))


if __name__ == "__main__":
    unittest.main()

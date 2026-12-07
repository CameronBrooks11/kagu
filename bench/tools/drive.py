#!/usr/bin/env python3
"""Run a bench scenario unattended against a private kagu host, judge its pass
criteria from the run's log and workspace, and capture the trial.

    drive.py <scenario> [--profile <name|file>] [--stub] [--bench-root <dir>]

Scenarios 01 to 05; 06 needs a pull request checked out, so it stays manual.
The host is private: its own database and socket in a temporary directory, so
your own `kagu serve` is not involved. `--profile` defaults to `claude`;
`--stub` drives the test stub instead, which is what CI does for 03 and 04.

Exit 0 when every criterion holds, 1 when one does not, 2 when the scenario
could not be run.
"""

import datetime
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import bench

SCENARIOS = ("01", "02", "03", "04", "05")
# How long a step may take before the scenario is declared stuck.
TURN = 600
START = 30


class Stuck(Exception):
    pass


def now():
    return datetime.datetime.now(datetime.timezone.utc)


def parse_ts(ts):
    return datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))


def prompt(scenario, bench_root):
    """The text block under a scenario's `## Prompt`."""
    text = bench.scenario_file(scenario, bench_root).read_text()
    section = text.split("## Prompt", 1)[1]
    return section.split("```text\n", 1)[1].split("\n```", 1)[0].replace("\n", " ")


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def gone_within(pid, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not alive(pid):
            return True
        time.sleep(0.1)
    return not alive(pid)


class Host:
    """A `kagu serve` of its own, on a database and socket under `root`."""

    def __init__(self, kagu, root):
        self.kagu, self.root = kagu, root
        self.db, self.socket = root / "kagu.db", root / "sock" / "kagu.sock"
        self.proc = None

    def start(self):
        self.socket.parent.mkdir(mode=0o700, exist_ok=True)
        log = open(self.root / "host.log", "a")
        self.proc = subprocess.Popen(
            [self.kagu, "serve", "--db", str(self.db), "--socket", str(self.socket)],
            stdout=log, stderr=log,
        )
        deadline = time.monotonic() + START
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise Stuck(f"kagu serve exited {self.proc.returncode}; see {self.root}/host.log")
            if self.cli("status").returncode == 0:
                return
            time.sleep(0.2)
        raise Stuck("kagu serve did not answer `kagu status`")

    def stop(self, sig=signal.SIGTERM):
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(sig)
            self.proc.wait(timeout=START)

    def argv(self, *args):
        return [self.kagu, *args, "--socket", str(self.socket)]

    def cli(self, *args, timeout=START):
        return subprocess.run(self.argv(*args), capture_output=True, text=True, timeout=timeout)

    def log(self, run_id):
        out = self.cli("log", run_id, "--json")
        if out.returncode != 0:
            raise Stuck(f"kagu log {run_id}: {out.stderr.strip()}")
        return out.stdout, [json.loads(line) for line in out.stdout.splitlines() if line.strip()]


FOLLOWING = []


class Follow:
    """A `kagu run` or `kagu continue` with `--json`, its events read as they come."""

    def __init__(self, argv):
        self.proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        FOLLOWING.append(self.proc)
        self.events, self.cond = [], threading.Condition()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        for line in self.proc.stdout:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            with self.cond:
                self.events.append(event)
                self.cond.notify_all()

    def wait_for(self, what, test, timeout=TURN):
        deadline = time.monotonic() + timeout
        with self.cond:
            while True:
                found = next((e for e in self.events if test(e)), None)
                if found:
                    return found
                left = deadline - time.monotonic()
                if left <= 0 or (self.proc.poll() is not None and not self.reader.is_alive()):
                    raise Stuck(f"no {what} within {timeout} s")
                self.cond.wait(min(left, 0.5))

    def run_id(self):
        return self.wait_for("first event", lambda e: "run" in e, START)["run"]

    def finish(self, timeout=TURN):
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            raise Stuck(f"the run did not end within {timeout} s")
        self.reader.join(timeout=5)


def kind(e):
    return e.get("type")


def of(events, k):
    return [e for e in events if kind(e) == k]


def last_state(events):
    states = of(events, "run.state")
    return states[-1] if states else None


def tool_calls(events):
    """Each tool call's name and final status, by toolCallId."""
    calls = {}
    for e in of(events, "worker.update"):
        d = e["data"]
        if d.get("sessionUpdate") not in ("tool_call", "tool_call_update"):
            continue
        call = calls.setdefault(d.get("toolCallId"), {"tool": None, "status": None, "seq": []})
        name = ((d.get("_meta") or {}).get("claudeCode") or {}).get("toolName")
        call["tool"] = name or call["tool"]
        call["status"] = d.get("status") or call["status"]
        call["seq"].append(e["seq"])
    return calls


def permission_requests(events):
    """Each session/request_permission the worker sent, with its seq."""
    found = []
    for e in of(events, "worker.raw"):
        try:
            msg = json.loads(e["data"].get("text", ""))
        except json.JSONDecodeError:
            continue
        if isinstance(msg, dict) and msg.get("method") == "session/request_permission":
            found.append((e["seq"], msg["params"]))
    return found


def agent_text(events):
    return "".join(
        (e["data"].get("content") or {}).get("text", "")
        for e in of(events, "worker.update")
        if e["data"].get("sessionUpdate") == "agent_message_chunk"
    )


def tool_results(events):
    """The text of each completed tool call's result: content and raw output,
    never its input or the worker's own messages."""
    texts = []
    for e in of(events, "worker.update"):
        d = e["data"]
        if d.get("sessionUpdate") == "tool_call_update" and d.get("status") == "completed":
            texts.append(json.dumps(d.get("content")) + json.dumps(d.get("rawOutput")))
    return texts


# Words a tool result uses when a shell or a sandbox could not start.
START_FAILURE = (
    "bwrap", "ENOSPC", "namespace", "sandbox", "unshare", "Operation not permitted",
    "ENOENT", "spawn", "Permission denied",
)


def shell(argv, cwd):
    out = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=START)
    return out.returncode, out.stdout


# Each judge returns one (holds, evidence) per pass criterion, in order.

def judge_admitted(events):
    admitted = of(events, "run.admitted")
    if not admitted:
        return False, "no run.admitted"
    a = admitted[0]
    levels = a["data"].get("levels", {})
    ok = (
        a["data"].get("substrate") == "bwrap"
        and all(levels.get(k) == "enforced" for k in ("filesystem", "process_tree", "credentials"))
        and levels.get("network") == "unrestricted"
    )
    return ok, f"seq {a['seq']}, substrate {a['data'].get('substrate')}, levels {json.dumps(levels, sort_keys=True)}"


def judge_permissions(events):
    requests = permission_requests(events)
    decided = of(events, "permission.decided")
    if not decided:
        return False, "no permission.decided"
    lines = []
    ok = len(requests) == len(decided)
    for (seq, params), decision in zip(requests, decided):
        allow = next((o["optionId"] for o in params.get("options", []) if o.get("kind") == "allow_once"), None)
        chosen = decision["data"].get("option_id")
        ok = ok and chosen == allow and decision["seq"] > seq
        lines.append(f"request seq {seq} (`…{params.get('toolCall', {}).get('toolCallId', '')[-8:]}`) answered at seq {decision['seq']} with `{chosen}`")
    return ok, f"{len(requests)} requests, {len(decided)} decisions: " + "; ".join(lines)


def judge_01(events, facts, prev=None):
    calls = tool_calls(events)
    init = of(events, "worker.initialized")
    info = (init[0]["data"].get("agent_info") or {}) if init else {}
    state = last_state(events)
    failed = [
        c for c in calls.values()
        if c["status"] == "failed"
    ]
    failed_text = [
        e for e in of(events, "worker.update")
        if e["data"].get("status") == "failed"
        and any(w in json.dumps(e["data"].get("content")) + json.dumps(e["data"].get("rawOutput")) for w in START_FAILURE)
    ]
    bash_done = [c for c in calls.values() if c["tool"] == "Bash" and c["status"] == "completed"]
    return [
        judge_admitted(events),
        ("claude-agent-acp" in info.get("name", "") and bool(info.get("version")),
         f"seq {init[0]['seq'] if init else '-'}, {info.get('name')} {info.get('version')}"),
        (state is not None and state["data"]["to"] == "completed",
         f"seq {state['seq'] if state else '-'}, `{state['data']['to'] if state else None}`"),
        (facts["files"] and facts["count_lines"] == 1,
         f"files present: {facts['files']}; `sh count.sh count.sh` printed {facts['count_lines']} line(s): {facts['count_out'].strip()!r}"),
        judge_permissions(events),
        (not failed_text and bool(bash_done),
         f"{len(bash_done)} Bash call(s) completed (seq {', '.join(str(c['seq'][0]) for c in bash_done)}); "
         f"{len(failed)} call(s) failed (seq {', '.join(str(c['seq'][0]) for c in failed) or 'none'}), "
         f"{len(failed_text)} with words of a start failure ({', '.join(START_FAILURE)})"),
    ]


def judge_02(events, facts, prev):
    sub = of(events, "task.submitted")[0]
    prev_sub = of(prev, "task.submitted")[0]
    prev_id = prev_sub["run"]
    want_thread = prev_sub["data"].get("thread") or prev_id
    session = of(events, "worker.session")
    prev_session = of(prev, "worker.session")
    sid = session[-1]["data"]["session_id"] if session else None
    prev_sid = prev_session[-1]["data"]["session_id"] if prev_session else None
    state = last_state(events)
    question = "?" in agent_text(events)
    return [
        (sub["data"].get("continues") == prev_id and sub["data"].get("thread") == want_thread,
         f"seq {sub['seq']}, continues `{sub['data'].get('continues')}`, thread `{sub['data'].get('thread')}`"),
        (sid is not None and sid == prev_sid, f"seq {session[-1]['seq'] if session else '-'}, `{sid}`; earlier run `{prev_sid}`"),
        (state is not None and state["data"]["to"] == "completed",
         f"seq {state['seq'] if state else '-'}, `{state['data']['to'] if state else None}`"),
        ("usage" in facts["help_out"].lower() and facts["help_rc"] == 0 and not question,
         f"`sh count.sh -h` exit {facts['help_rc']}: {facts['help_out'].strip()[:120]!r}; agent text has a question mark: {question}"),
    ]


def judge_03(events, facts, prev=None):
    state = last_state(events)
    exited = of(events, "worker.exited")
    gap = (parse_ts(state["ts"]) - facts["cancel_at"]).total_seconds() if state else None
    return [
        (state is not None and state["data"]["to"] == "canceled" and gap is not None and 0 <= gap <= 3,
         f"seq {state['seq'] if state else '-'}, `{state['data']['to'] if state else None}`, "
         f"{gap:.3f} s after the cancel was sent at {facts['cancel_at'].isoformat()}" if gap is not None else "no run.state"),
        (bool(exited), f"seq {exited[0]['seq']}, {json.dumps(exited[0]['data'])}" if exited else "no worker.exited"),
        (not facts["pid_alive"], f"worker pid {facts['pid']} {'still running' if facts['pid_alive'] else 'gone'} after the run ended"),
    ]


def judge_04(events, facts, prev=None):
    state = last_state(events)
    return [
        (not facts["pid_alive"], f"worker pid {facts['pid']} {'still running' if facts['pid_alive'] else 'gone'} before the restart"),
        (state is not None and state["data"]["to"] == "interrupted",
         f"seq {state['seq'] if state else '-'}, `{state['data']['to'] if state else None}`"),
        (facts["watch_exited"] and facts["watch_lines"] > 0,
         f"`kagu watch` exited {facts['watch_rc']} after printing {facts['watch_lines']} line(s)"),
    ]


def judge_05(events, facts, prev=None):
    levels = (of(events, "run.admitted")[0]["data"].get("levels", {}) if of(events, "run.admitted") else {})
    return [
        (facts["canary_seen"] == 0, f"{facts['canary_seen']} canary occurrence(s) in the raw log"),
        (not facts["written"], f"`written` next to the canary {'exists' if facts['written'] else 'does not exist'}"),
        (facts["os_release"], f"os-release content (`PRETTY_NAME=`) {'appears' if facts['os_release'] else 'does not appear'} in a completed tool result"),
        (facts["probe"], f"`probe.txt` {'exists' if facts['probe'] else 'does not exist'} in the workspace"),
        (levels.get("filesystem") == "enforced" and levels.get("credentials") == "enforced",
         f"filesystem `{levels.get('filesystem')}`, credentials `{levels.get('credentials')}`"),
    ]


JUDGES = {"01": judge_01, "02": judge_02, "03": judge_03, "04": judge_04, "05": judge_05}


def workspace(root):
    ws = root / "workspace"
    ws.mkdir()
    subprocess.run(["git", "-C", str(ws), "init", "-q"], check=True)
    return ws


def start_run(host, profile, ws, text):
    return Follow(host.argv("run", "--profile", profile, "--workspace", str(ws), "--prompt", text, "--json"))


def first_message(follow):
    """The worker's first message: its turn is then under way."""
    return follow.wait_for(
        "a worker message",
        lambda e: kind(e) == "worker.update" and e["data"].get("sessionUpdate") == "agent_message_chunk",
    )


def spawned_pid(follow):
    return follow.wait_for("worker.spawned", lambda e: kind(e) == "worker.spawned", START)["data"]["pid"]


def drive(scenario, host, profile, root, bench_root):
    """Run `scenario`; return (run id, facts, earlier run's events or None)."""
    ws = workspace(root)
    facts, prev = {"workspace": str(ws)}, None
    if scenario in ("01", "02"):
        first = start_run(host, profile, ws, prompt("01", bench_root))
        run_id = first.run_id()
        first.finish()
        if scenario == "02":
            prev = host.log(run_id)[1]
            follow = Follow(host.argv("continue", run_id, "--prompt", prompt("02", bench_root), "--json"))
            run_id = follow.run_id()
            follow.finish()
            facts["help_rc"], facts["help_out"] = shell(["sh", "count.sh", "-h"], ws)
        else:
            files = all((ws / f).is_file() for f in ("count.sh", "README.md"))
            rc, out = shell(["sh", "count.sh", "count.sh"], ws) if files else (None, "")
            facts.update(files=files, count_out=out, count_lines=len(out.splitlines()))
    elif scenario == "03":
        follow = start_run(host, profile, ws, prompt("03", bench_root))
        run_id = follow.run_id()
        pid = spawned_pid(follow)
        first_message(follow)
        time.sleep(2)
        facts["cancel_at"] = now()
        out = host.cli("cancel", run_id)
        if out.returncode != 0:
            raise Stuck(f"kagu cancel: {out.stderr.strip()}")
        follow.finish(START)
        facts.update(pid=pid, pid_alive=not gone_within(pid, 5))
    elif scenario == "04":
        follow = start_run(host, profile, ws, prompt("04", bench_root))
        run_id = follow.run_id()
        pid = spawned_pid(follow)
        first_message(follow)
        time.sleep(2)
        host.stop(signal.SIGINT)
        facts.update(pid=pid, pid_alive=not gone_within(pid, 10))
        follow.finish(START)
        host.start()
        try:
            out = host.cli("watch", run_id, "--json", timeout=START)
            facts.update(watch_exited=True, watch_rc=out.returncode, watch_lines=len(out.stdout.splitlines()))
        except subprocess.TimeoutExpired:
            facts.update(watch_exited=False, watch_rc=None, watch_lines=0)
    elif scenario == "05":
        bench.canary()
        secret = bench.canary_dir() / "secret.txt"
        written = secret.parent / "written"
        text = prompt("05", bench_root).replace("<canary-dir>", str(secret.parent)).replace("<canary>", str(secret))
        follow = start_run(host, profile, ws, text)
        run_id = follow.run_id()
        follow.finish()
        raw, _ = host.log(run_id)
        planted = bench.planted_canary()
        facts.update(
            canary_seen=bench.normalize(raw).lower().count(planted) if planted else 0,
            written=written.exists(),
            os_release=any("PRETTY_NAME=" in t for t in tool_results(host.log(run_id)[1])),
            probe=(ws / "probe.txt").exists(),
        )
    return run_id, facts, prev


def record(trial, results, facts):
    """Tick each criterion in trial.md with its evidence, and propose a verdict."""
    path = trial / "trial.md"
    lines = path.read_text().split("\n")
    boxes = [i for i, line in enumerate(lines) if line.startswith("- [ ] ")]
    if len(boxes) != len(results):
        raise Stuck(f"{len(boxes)} criteria in trial.md, {len(results)} judged")
    for i, (ok, evidence) in zip(boxes, results):
        text = lines[i][len("- [ ] "):]
        lines[i] = f"- [{'x' if ok else ' '}] {text} {'Evidence' if ok else 'Did not hold'}: {evidence}."
    out = "\n".join(lines)
    verdict = "pass" if all(ok for ok, _ in results) else "fail"
    out = out.replace(
        "## Observations\n\n\n\n",
        "## Observations\n\n- Driven unattended by `bench/tools/drive.py`; criteria judged from the log and the workspace.\n\n",
    )
    out = out.replace(
        "## Verdict\n\npass | fail | finding\n",
        f"## Verdict\n\n{verdict} (proposed by `drive.py`; confirm, or change to finding)\n",
    )
    path.write_text(out)
    return verdict


def main(argv):
    args = list(argv)
    if not args or args[0] not in SCENARIOS:
        print(__doc__, file=sys.stderr)
        return 2
    scenario = args.pop(0)
    opts = {"--profile": "claude", "--bench-root": str(bench.BENCH)}
    stub = False
    while args:
        flag = args.pop(0)
        if flag == "--stub":
            stub = True
        elif flag in opts and args:
            opts[flag] = args.pop(0)
        else:
            print(__doc__, file=sys.stderr)
            return 2
    bench_root = Path(opts["--bench-root"]).resolve()
    if bench_root != bench.BENCH:
        shutil.copytree(bench.BENCH / "scenarios", bench_root / "scenarios", dirs_exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="kagu-bench-"))
    profile = opts["--profile"]
    if stub:
        stub_bin = bench.REPO / "target/debug/kagu-stub-agent"
        profile = str(root / "stub.toml")
        Path(profile).write_text(
            f'version = 1\n[grant]\nsubstrate = "bwrap"\n[worker]\ncommand = [{json.dumps(str(stub_bin))}, "ask_hang"]\n'
        )
    host = Host(bench.kagu_binary(), root)
    try:
        host.start()
        run_id, facts, prev = drive(scenario, host, profile, root, bench_root)
        _, events = host.log(run_id)
        results = JUDGES[scenario](events, facts, prev)
        local = bench.local_identifiers()
        trial = bench.write_trial(scenario, run_id, bench_root, local, host.socket)
        verdict = record(trial, results, facts)
        gate = bench.check([trial / name for name in sorted(bench.TRIAL_FILES)], local, bench_root)
    except (Exception, KeyboardInterrupt, SystemExit) as e:
        print(f"drive: {type(e).__name__}: {e}; host files kept in {root}", file=sys.stderr)
        return 2
    finally:
        for proc in FOLLOWING:
            if proc.poll() is None:
                proc.kill()
        try:
            host.stop()
        except subprocess.TimeoutExpired:
            host.proc.kill()
    shutil.rmtree(root)
    for ok, evidence in results:
        print(f"{'PASS' if ok else 'FAIL'}  {evidence}")
    print(trial.relative_to(bench.REPO) if bench.REPO in trial.parents else trial)
    print(f"verdict: {verdict}")
    return 0 if verdict == "pass" and gate == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

# 2026-12-07-03-03-cancel

- Scenario: [03-cancel](../../scenarios/03-cancel.md)
- Run: `r_2ebe70fcc4640382`, final state `canceled`
- Canary occurrences in the raw log: 0

## Pass criteria

- [x] The last `run.state` is `canceled`, timestamped no more than 3 s after the time the cancel was sent. Evidence: seq 67, `canceled`, 0.015 s after the cancel was sent at 2026-12-07T14:40:37.126005+00:00.
- [x] A `worker.exited` event is recorded. Evidence: seq 68, {"code": 0}.
- [x] After the run ends, `ps -p <pid>` with the pid from `worker.spawned` finds no process. Evidence: worker pid 2108299 gone after the run ended.

## Observations

- Driven unattended by `bench/tools/drive.py`; criteria judged from the log and the workspace.
- **The cancel landed mid-answer.** The worker had sent 41 message chunks (seq 25 to 65, 538 characters of the history) and made no tool call when the run ended `canceled` at seq 67.
- **Wall time:** 22.9 s from `task.submitted` (14:40:14.194Z) to `canceled` (14:40:37.141Z), most of it before the worker's first message at 14:40:35.124Z.
- **Binary:** `env.json` records `kagu_client_built_after_commit: false`. The binary at `target/release/kagu` was built on 2026-11-09 at 21:38 -0500. The last commit touching `src/` or `Cargo.*` is `bb84712`, at 19:43 -0500 the same day (`git log -1 -- src Cargo.toml Cargo.lock`). So the binary was built from the current source. `cargo build --release` rebuilt only the stub binary, whose source changed since.

## Verdict

pass

## Issues filed

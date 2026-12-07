# 2026-12-07-04-04-recovery

- Scenario: [04-recovery](../../scenarios/04-recovery.md)
- Run: `r_c578126fef80e972`, final state `interrupted`
- Canary occurrences in the raw log: 0

## Pass criteria

- [x] Before the restart, `ps -p <pid>` with the pid from `worker.spawned` finds no process: the worker died with the host. Evidence: worker pid 2248963 gone before the restart.
- [x] After the restart, the run's last `run.state` is `interrupted`. Evidence: seq 66, `interrupted`.
- [x] `kagu watch <run>` started after the restart prints the run and exits. Evidence: `kagu watch` exited 1 after printing 66 line(s).

## Observations

- Driven unattended by `bench/tools/drive.py`; criteria judged from the log and the workspace.
- **The host died mid-answer.** The worker had sent 41 message chunks (seq 25 to 65) and made no tool call. The restarted host recorded `interrupted` at seq 66, 29.3 s after `submitted`.
- **No `worker.exited` event:** the host that would have recorded the exit was the process that died. Recovery records only the run's end state.
- **Binary:** `env.json` records `kagu_source_commit` `bb84712` and `kagu_client_built_after_source_commit: true`.

## Verdict

pass

## Issues filed

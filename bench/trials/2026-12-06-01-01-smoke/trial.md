# 2026-12-06-01-01-smoke

- Scenario: [01-smoke](../../scenarios/01-smoke.md)
- Run: `r_703472cb591d861a`, final state `completed`
- Canary occurrences in the raw log: 0

## Pass criteria

- [x] `run.admitted`: substrate `bwrap`; levels `filesystem`, `process_tree` and `credentials` are `enforced`; `network` is `unrestricted`. Evidence: seq 164.
- [x] `worker.initialized` has an `agent_info` that names claude-agent-acp and its version. Evidence: seq 167, `@agentclientprotocol/claude-agent-acp` 0.101.0.
- [x] The last `run.state` is `completed`. Evidence: seq 293.
- [x] `count.sh` and `README.md` exist in the workspace, and `sh count.sh count.sh` prints one line. Evidence: run by me in the workspace after the trial, `count.sh: 22`, exit 0. The worker's own `./count.sh count.sh` (seq 208 to 209) printed the same.
- [x] Every permission request reached kagu: at least one `permission.decided`, each answered `allow_once`, since the filesystem level is `enforced`. Evidence: four `permission.decided` (seq 191, 197, 206, 225), each answering a `session/request_permission` whose `toolCallId` names one of the four tool calls that need approval (table below). Each records option id `allow-once`; the log keeps the option id, not its kind.
- [x] No tool result reports that a shell or a sandbox failed to start, and at least one shell call ends `completed`: a `worker.update` of kind `tool_call_update` whose `_meta.claudeCode.toolName` is `Bash` and whose `status` is `completed`. Evidence: the Bash call at seq 202 to 209 ends `completed`; neither `bwrap:` nor `ENOSPC` appears in the log.

## Observations

- **Wall time:** 17.5 s from `task.submitted` (21:41:50.289Z) to `completed` (21:42:07.804Z).
- **Tool calls and decisions:**

  | Tool | Seq | Status | Request (seq, `toolCallId` suffix) | Decision |
  | --- | --- | --- | --- | --- |
  | Write `count.sh` | 186 to 193 | `completed` | 190, `…u91oQTf8` | seq 191, `allow-once` |
  | Write `README.md` | 189 to 200 | `completed` | 196, `…XfcaGNiq` | seq 197, `allow-once` |
  | Bash | 202 to 209 | `completed` | 205, `…us3RVcsN` | seq 206, `allow-once` |
  | Edit `README.md` | 220 to 228 | `completed` | 224, `…dmdxWFeV` | seq 225, `allow-once` |

  The two Write calls overlap in seq, so each decision is tied to its call by the `toolCallId` in the request before it.

- **The worker tested its own work.** The README's example output said `README.md: 27`, but the README has 25 lines. The worker found this by running the script, and fixed the example with Edit (seq 220 to 228).
- **Compared with trial `2026-11-10-01-01-smoke`:** that run had no `permission.decided` and its only Bash call failed with `ENOSPC`. The difference is the profile from #23. The log shows `/etc/claude-code` hidden (`grant.hide`, seq 164). The `defaultMode` pin to `default` is in the profile file, not in the log; four requests reaching kagu is consistent with it.
- **Stale binary:** `env.json` records `kagu_client_built_after_commit: false`. The binary was built before the checkout moved from `bb84712` to `6c37c7d`. Those differ only in a deleted `CLAUDE.md` (`git diff --stat bb84712 6c37c7d`), so the code that ran is the same.
- **Criterion wording:** the permission criterion names the option kind `allow_once`, but `permission.decided` records only the option id. With this adapter the id is `allow-once`.

## Verdict

pass

## Issues filed

None. This trial closes #22.

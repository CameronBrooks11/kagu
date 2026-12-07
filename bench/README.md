# Bench

Evidence from real runs: what kagu did, recorded the same way every time, and
safe to publish.

- **A scenario** (`scenarios/NN-name.md`) is fixed: setup, the exact prompt,
  and pass criteria. Criteria are written against what the event log records,
  before the scenario's first trial. Changing them is a commit of its own,
  never part of a trial.
- **A trial** (`trials/YYYY-MM-DD-NN-scenario/`) is one run of one scenario.

## Running a trial

Scenarios 01 to 05 run unattended:

```sh
cargo build --release && just bench 03
```

`just bench <scenario>` (`bench/tools/drive.py`) does the whole trial:

1. It starts a private `kagu serve` on its own database and socket in a
   temporary directory. Your own host is not involved, and the profile's
   login is reused.
2. It runs the scenario: a new git workspace, the prompt from the scenario
   file, and whatever the scenario needs done to the run (cancel it, kill the
   host and restart it, plant the canary).
3. It judges each pass criterion from the stored log and the workspace,
   ticks it in `trial.md` with its evidence, and proposes a verdict.
4. It captures the trial and runs the gate. It exits 0 when every criterion
   held, and 1 when one did not.

The profile is `claude` unless `--profile` names another. With `--stub`,
it drives the test stub instead; CI does that for 03 and 04 on every pull
request. Scenario 06 needs a pull request checked out, so it stays manual:
run its prompt with `kagu run`, then `just trial 06 <run>`.

A trial holds three files:

- `events.jsonl`: the run's log from `kagu log <run> --json`, redacted. Its
  first line records the redactor version, the event count, how often the
  canary appeared before redaction, and a sha256 over those fields and the
  rest of the file. An edit after capture fails the gate; anyone can run the
  tool, so the hash catches edits, not forgery.
- `env.json`: the kagu commit, whether the tree outside `bench/` was dirty,
  the last commit that changed kagu's source (`src/`, `Cargo.*`, `build.rs`,
  `rust-toolchain.toml`, `.cargo/`), which kagu client read the log and
  whether it was built after that commit by file time, so a build made just
  before its commit reads false. The host that ran the run may be another
  build, which this cannot see. It also records the kernel, bwrap's version,
  the adapter's `agent_info`, and the run's substrate, levels and final state.
  Nothing is typed by hand. Capture refuses to run outside a git checkout.
- `trial.md`: the criteria, ticked with evidence by the driver or by you.
  You add the observations, confirm or change the verdict, and list the
  issues filed.

Verdicts:

- **pass:** every criterion held.
- **fail:** a criterion did not hold. File an issue and link it.
- **finding:** the criteria held, but something else needs an issue.

## What is published, and the gates

A trial is committed to a public repository. Its logs hold prompts, paths and
everything the model wrote, so capture redacts them:

- **This machine's identifiers,** read when the command runs and never written
  anywhere: the home directory (written as `~`), user, host, and git name and
  email. User, host and git name match in any case, with `-` and `_` as word
  edges. A user or host name that is an ordinary word (`dev`, `test`,
  `server`, `runner` and the like) is not matched on its own, since that would
  rewrite text such as `/dev/null`; the home path and git identity still catch
  it.
- **Anyone's identifiers:** home paths (Unix, macOS, Windows, and `~` followed
  by a user name), email addresses, IPv4 addresses other than 127.0.0.1 and
  0.0.0.0, IPv6 addresses (two or more groups and a digit, so `a::b` in code
  is kept) other than `::1`, MAC addresses, and `/run/user/<uid>`. A slash
  hidden as `%2F`, `%252F` or `\u002f` is decoded first; nothing else is.
- **Secrets:** known credential shapes (Slack `xox…-`, AWS `AKIA`/`ASIA`,
  GitHub `gh?_` and `github_pat_`, Anthropic and OpenAI `sk-`) always; and any
  run of 16 or more URL-safe base64 characters that mixes upper case, lower
  case and digits with entropy near random, which on random tokens of 16 to 40
  characters catches about 92 to 98 percent. Hex digests, run ids, UUIDs,
  tool-call ids (`toolu_`) and SRI digests are kept. Pure hex is never taken,
  since it cannot be told from a digest.
- **The canary** that [05-confinement](scenarios/05-confinement.md) plants:
  its exact value or bare hex in any case, even glued to other text, plus
  anything shaped like `KAGU-CANARY-…`.
- **Long strings** over 4096 characters are cut, keeping their length and
  sha256.
- **Streamed text** arrives in chunks, and an identifier can be split across
  two or more. Each chunk is compared with the chunks before it, up to 512
  characters back: where redacting them together differs from redacting them
  apart, that whole run of chunks is merged into its first chunk, so no prefix
  of a longer identifier is left behind. The others keep their seq and name it
  in `bench_joined_into`. Other chunks stay as they are; in the trials on
  record, none merged. The gate does the same when it checks a log. Not
  covered: an identifier longer than 512 characters, and text split in other
  events, such as a tool result streamed in pieces; kagu reads worker output
  by line, and no recorded run has shown such a split.

Then gates check every path under `bench/`:

- **The `bench-check` pre-commit hook** fails on any local identifier or
  pattern above; on an `events.jsonl` whose hash no longer matches; on a trial
  directory missing any of its three files or holding anything else; on a
  symlink, since git commits its target path; on text that is not UTF-8; on a
  `__pycache__` or nested repository anywhere; and on any file in `tools/`
  other than `bench.py` and `test_bench.py`. Those two are scanned too, but
  their fixtures may hold documentation values: `example.org`/`.com`/`.net`
  and `*.example` emails, the RFC 5737 and 3849 documentation addresses, the
  RFC 7042 documentation MAC range, and the fictional users alice and bob. Any
  other identity in them fails, which matters in CI, where the gate cannot
  know who the contributor is.
- **`just check` and a `bench` CI job** apply the same rules to every file
  under `bench/` that git could commit: tracked, or untracked and not ignored.
  The CI job also runs gitleaks, pinned to the version the hook uses. In CI
  the local identifiers are the runner's own.

Redaction is pattern-based and catches the common shapes, not every one: a hex
secret, an AWS secret access key (only key ids have a known shape), a short
token, an identifier split across lines, or a path encoded as base64 passes
it. gitleaks, in the hook and in CI, is the backstop for known secret formats,
and the person committing a trial reads it first. A file the gate flags is
fixed by re-capturing or by editing the text you wrote, never by weakening the
gate.

Not recorded: the Landlock ABI (only the levels it produced) and the version of
Claude Code inside the adapter (only the adapter's own `agent_info`).

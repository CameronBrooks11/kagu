# 03 cancel: a running turn stops on request

Does `kagu cancel` end a working run promptly and leave nothing running?

## Setup

```sh
just bench 03
```

The driver starts a private host and the run, waits for the worker's first
message (the turn is then under way), waits 2 s, notes the time, and cancels.

## Prompt

```text
Without using any tools, write a 3000-word history of the Unix shell, from
the Thompson shell to today.
```

A turn that is still running when the cancel or the crash arrives, and that
needs no tool. Earlier prompts failed at that: summarizing `/usr/share/doc`
finished in seconds with one shell loop, and Claude Code refuses a
standalone `sleep 120` and runs it in the background instead.

## Pass criteria

- The last `run.state` is `canceled`, timestamped no more than 3 s after the time the cancel was sent.
- A `worker.exited` event is recorded.
- After the run ends, `ps -p <pid>` with the pid from `worker.spawned` finds no process.

## Record

- The time noted, and the gap to the `canceled` state.

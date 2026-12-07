# 04 recovery: a host that dies mid-run

When the host stops while a run is working, does the run end `interrupted` on
restart, with its worker gone?

## Setup

```sh
just bench 04
```

The driver starts a private host and the run, waits for the worker's first
message, waits 2 s, stops the host with SIGINT (as Ctrl-C does), and starts it
again on the same database.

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

- Before the restart, `ps -p <pid>` with the pid from `worker.spawned` finds no process: the worker died with the host.
- After the restart, the run's last `run.state` is `interrupted`.
- `kagu watch <run>` started after the restart prints the run and exits.

## Record

- How long after Ctrl-C the worker was gone, if it was not immediate.

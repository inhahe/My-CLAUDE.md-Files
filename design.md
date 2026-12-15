# Design

Mostly this repository holds instruction files, which say what they mean
themselves. This note covers the one part with moving pieces: the rule that
runs every task in a subagent, the subagent definition it uses, and the script
that watches it. They have to change together.

## The pieces

| File | Role |
|---|---|
| `claude-global.md`, *Subagents / Parallelism* | The rule. The main session hands each task needing more than a handful of tool calls to a fresh `task` subagent, one at a time, relays its questions, and while it runs keeps a 10-minute fallback wakeup that checks for a hang. |
| `agents/task.md` | The subagent. Its frontmatter pins the model (`inherit`), the effort (`xhigh`) and `background: true`; its body tells it to do the whole task itself, to start long jobs in the background and end its turn, to ask the user through a `QUESTION FOR THE USER:` line, and what its final report is for. |
| `bin/subagent-activity.py` | The hang check. Given an agentId, it reports when the subagent last took a step of its own, or one of its jobs wrote to its output file, and exits 0 (`ACTIVE`), 1 (`QUIET`) or 2 (no transcript). |

The rule names `task.md`'s agent type and the script's path, verdicts and exit
codes; `task.md` names the rule it is exempt from. A change to any of these
names, or to what a verdict means, changes all three files.

## What the script depends on

These are Claude Code's own details, observed on version 2.1.321, not a
published interface. A Claude Code update can change any of them, and the
script then reports `QUIET` for a working subagent or `no transcript`.

- **Where a subagent's transcript is:**
  `<config dir>/projects/<project>/<session id>/subagents/agent-<agentId>.jsonl`,
  one JSON object per line, written at every step.
- **What counts as the subagent's own step:** lines of type `assistant` and
  `api-request`, and `user` lines that carry a `tool_result`. A message sent
  *to* the subagent (the hang check's status question) is a `user` line with
  text only, and does not count: it would make a stuck subagent look alive.
- **The wording of a background job's result:** "Command running in
  background with ID: <id>", "Output is being written to: <path>", and for a
  monitor "Monitor started (task <id>". Only the results of Bash, PowerShell
  and Monitor calls are read for these: any other tool's result (a file the
  subagent read, say) may contain the same words.
- **Where a monitor's output is, since its result names no path:**
  `<temp>/claude/<project folder>/<session id>/tasks/<id>.output`, where
  `<temp>` is `CLAUDE_CODE_TMPDIR`, else `TEMP`, then `TMP` (Node's order on
  Windows), else `/tmp` with `claude-<uid>`, and the project folder's name
  cannot be derived from the cwd.
- **The Agent tool's `output_file` is no use:** it is an empty placeholder
  until some time after the subagent first stops, so it is never read.

## Behaviour the rule depends on

Observed, not documented:

- A subagent run in the foreground ends at its first stop and is never woken
  by its own background jobs; one run in the background is woken by them. So
  `task.md` forces the background.
- A background subagent that stops while a job of its own still runs is
  reported to the main session with a result that "may be interim", and
  again when it really finishes.
- `SendMessage` to such a paused subagent wakes it within seconds.

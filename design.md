# Design

Mostly this repository holds instruction files, which say what they mean
themselves. This note covers the one part with moving pieces: the rule that
runs every task in a subagent, the subagent definition it uses, and the script
that watches it. They have to change together.

## The pieces

| File | Role |
|---|---|
| `claude-global.md`, *Subagents / Parallelism* | The rule. The main session hands each task needing more than a handful of tool calls to a fresh `task` subagent, one subagent per separable item, in parallel where they cannot collide. It hands no new work to a subagent still running, relays each report as it arrives and each question, and while a subagent runs keeps a 10-minute fallback wakeup that checks for a hang. |
| `claude-global.md`, *Code review* | The main session, not the subagent, runs the review of a subagent's commits, in the background, batching runs that finish close together, and hands the findings to a fresh subagent. A subagent that pushes its own work reviews it itself first. |
| `agents/task.md` | The subagent. Its frontmatter pins the model (`inherit`), the effort (`xhigh`) and `background: true`; its body tells it to do the whole task itself except the review, to run short jobs in the foreground and keep working while longer ones run in the background, to ask the user through a `QUESTION FOR THE USER:` line, and to end its report with the commit range for the review. |
| `settings.json`, `"subagentPromptCacheTtl": "1h"` | Keeps a subagent's prompt cache for an hour instead of 5 minutes, so a subagent that waits on a long job does not write its whole context to the cache again. The rule says it is set; it is not in this repository. |
| `bin/subagent-activity.py` | The hang check. Given an agentId, it reports when the subagent last took a step of its own, or one of its jobs wrote to its output file, and exits 0 (`ACTIVE`), 1 (`QUIET`) or 2 (no transcript). |

The rule names `task.md`'s agent type and the script's path, verdicts and exit
codes; `task.md` names the two rules it is exempt from (running each task in a
subagent, and the code review), and the *Code review* rule names what
`task.md`'s report ends with. A change to any of these names, or to what a
verdict means, changes all the files involved.

## Why it is shaped this way

The rule exists to keep the main session's context small: re-reading a long
main session's context on every request is what used up the usage limits. A
measurement of the first days under it (2026-12-15 to 17) showed what else
matters:

- **A subagent's context grows like any session's,** by about 1.5k tokens a
  call, so a run that does many items costs nearly as much per request as the
  main session it relieves. Hence one subagent per item.
- **A subagent reports only once, at the end of its run.** Work handed to a
  running one waited a median 40 minutes, and a review inside the run held its
  report back by a median 25. Hence no new work for a running subagent, and the
  review moved to the main session.
- **The default prompt cache of a subagent lasts 5 minutes,** and rewriting it
  after each longer wait came to 13% of subagent usage. Hence the setting.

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

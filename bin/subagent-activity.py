"""When did a background subagent last show any sign of life?

    python ~/bin/subagent-activity.py <agent id> [--quiet-after MINUTES]

The hang check in claude-global.md ("Subagents / Parallelism") runs this on
each fallback wakeup while a `task` subagent works.  It reads two things:

* the subagent's own transcript, which the CLI writes at every step
  (<config dir>/projects/<project>/<session>/subagents/agent-<id>.jsonl).
  Only the subagent's own entries count -- its model requests and replies,
  and its tools' results -- by their timestamps, not the file's: a message
  sent *to* it (the hang check's own status question) is written there too,
  and is no sign that it is alive;
* the output files of the background jobs and monitors it started, found
  from what its Bash, PowerShell and Monitor results say.  Other tools'
  results are not read: a file it read may contain the same words.

Not the Agent tool's `output_file`: that is an empty placeholder until the CLI
links it to the transcript, some time after the subagent first stops.

Prints each signal's age, then a verdict, and exits with its status:

    ACTIVE  newest sign of life 3.2 min ago     (exit 0)
    QUIET   nothing for 41.0 min                (exit 1)
    no transcript for agent <id>                (exit 2: not an agentId)

When the subagent's last step is a tool call with no result yet, a line says
so: a long command, or a permission prompt waiting for the user.  QUIET can
also mean only that a job writes its output to a file of its own; the status
question in the rule's next step tells the cases apart.

It streams the transcript line by line and prints only times and names, so
it is safe on a transcript far too big to read.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

JOB_TOOLS = {"Bash", "PowerShell", "Monitor"}
JOB_ID = re.compile(r"Command running in background with ID: ([A-Za-z0-9_-]+)")
MONITOR_ID = re.compile(r"Monitor started \(task ([A-Za-z0-9_-]+)")
# Anchored on the task file itself, tasks/<id>.output, so a temp root named
# like `build.outputs` cannot cut the path short.
OUTPUT_PATH = re.compile(
    r"Output is being written to: (.+?[\\/]tasks[\\/]([A-Za-z0-9_-]+)\.output)")


def config_dirs() -> list[Path]:
    """CLAUDE_CONFIG_DIR first (the account this session runs as), then every
    ~/.claude* directory, in case the subagent ran under another one."""
    dirs: list[Path] = []
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    if env:
        dirs.append(Path(env))
    for d in sorted(Path.home().glob(".claude*")):
        if d.is_dir() and d not in dirs:
            dirs.append(d)
    return dirs


def find_transcript(agent_id: str) -> Path | None:
    """The subagent's transcript, or None when no config dir has one."""
    name = f"agent-{agent_id}.jsonl"
    for cfg in config_dirs():
        hits = list((cfg / "projects").glob(f"*/*/subagents/{name}"))
        if hits:
            return max(hits, key=lambda p: p.stat().st_mtime)
    return None


def _epoch(stamp: str | None) -> float | None:
    """Seconds since the epoch for a transcript timestamp, or None."""
    if not stamp:
        return None
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _text(content) -> str:
    if isinstance(content, list):
        return " ".join(b.get("text", "") for b in content if isinstance(b, dict))
    return content if isinstance(content, str) else ""


class Reading:
    """What one pass over the transcript found."""

    def __init__(self) -> None:
        self.last_own: float | None = None      # newest entry of its own
        self.pending: dict[str, tuple[str, float | None]] = {}  # open calls
        self.job_ids: list[str] = []
        self.job_paths: dict[str, Path] = {}


def read_transcript(transcript: Path) -> Reading:
    """One streaming pass: the newest entry the subagent itself wrote, its
    tool calls still waiting for a result, and its jobs' IDs and paths."""
    r = Reading()
    tool_names: dict[str, str] = {}
    with open(transcript, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            kind = entry.get("type")
            when = _epoch(entry.get("timestamp"))
            content = (entry.get("message") or {}).get("content")
            own = kind in ("assistant", "api-request")
            if kind == "assistant" and isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        tool_names[block.get("id", "")] = block.get("name", "")
                        r.pending[block.get("id", "")] = (block.get("name", ""), when)
            if kind == "user" and isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict) or block.get("type") != "tool_result":
                        continue
                    own = True
                    use_id = block.get("tool_use_id", "")
                    r.pending.pop(use_id, None)
                    if tool_names.get(use_id) not in JOB_TOOLS:
                        continue
                    text = _text(block.get("content"))
                    r.job_ids += JOB_ID.findall(text) + MONITOR_ID.findall(text)
                    for path, job in OUTPUT_PATH.findall(text):
                        r.job_paths[job] = Path(path)
            if own and when is not None:
                r.last_own = when if r.last_own is None else max(r.last_own, when)
    return r


def cli_tasks_dirs(session_id: str) -> set[Path]:
    """The session's task output directories under the CLI's temp root,
    chosen as the CLI chooses it: CLAUDE_CODE_TMPDIR, else on Windows TEMP,
    then TMP (Node's order), else /tmp; then any project folder name."""
    base = os.environ.get("CLAUDE_CODE_TMPDIR")
    if not base:
        if os.name == "nt":
            up = {k.upper(): v for k, v in os.environ.items()}
            base = up.get("TEMP") or up.get("TMP") or ""
        else:
            base = "/tmp"
    if not base:
        return set()
    name = "claude" if os.name == "nt" else f"claude-{os.getuid()}"
    return {d for d in (Path(base) / name).glob(f"*/{session_id}/tasks")
            if d.is_dir()}


def job_outputs(r: Reading, transcript: Path) -> list[Path]:
    """The output file of every job and monitor the subagent started: the
    path its result stated, or, for one that stated none (a monitor), its
    file in the tasks directory another result named or, failing that, the
    session's own under the CLI's temp root (the transcript sits in
    <session id>/subagents/)."""
    jobs = list(dict.fromkeys([*r.job_ids, *r.job_paths]))
    tasks_dirs = {p.parent for p in r.job_paths.values()}
    if not tasks_dirs and any(j not in r.job_paths for j in jobs):
        tasks_dirs = cli_tasks_dirs(transcript.parent.parent.name)
    out: list[Path] = []
    for job in jobs:
        if job in r.job_paths:
            out.append(r.job_paths[job])
        else:
            out.extend(d / f"{job}.output" for d in tasks_dirs)
    return out


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("agent_id", help="the agentId the Agent tool returned")
    ap.add_argument("--quiet-after", type=float, default=30.0, metavar="MINUTES",
                    help="minutes without a sign of life before the verdict "
                         "is QUIET (default 30)")
    args = ap.parse_args(argv)
    agent_id = args.agent_id.removeprefix("agent-")

    transcript = find_transcript(agent_id)
    if transcript is None:
        print(f"no transcript for agent {agent_id}: pass the agentId the "
              f"Agent tool returned")
        return 2
    now = time.time()
    r = read_transcript(transcript)
    newest = r.last_own or 0.0
    if r.last_own is not None:
        print(f"  {(now - r.last_own) / 60:7.1f} min ago  its own last step "
              f"({transcript.name})")
    for path in job_outputs(r, transcript):
        try:
            mtime = path.stat().st_mtime
        except OSError:
            print(f"  missing   {path.name}")
            continue
        newest = max(newest, mtime)
        print(f"  {(now - mtime) / 60:7.1f} min ago  {path.name}")
    for name, since in r.pending.values():
        age = f"{(now - since) / 60:.1f} min" if since else "a while"
        print(f"  waiting on its {name} call for {age}: a long command, or a "
              f"permission prompt waiting for the user")
    age = (now - newest) / 60
    if age < args.quiet_after:
        print(f"ACTIVE  newest sign of life {age:.1f} min ago")
        return 0
    print(f"QUIET   nothing for {age:.1f} min")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

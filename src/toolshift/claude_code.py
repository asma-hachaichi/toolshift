"""Run cases through headless Claude Code (`claude -p`) on the user's own Claude login.

No API key is needed, and the model sees tools the way Claude Code users see them: Claude
Code's own system prompt, its way of listing MCP tools, and its tool search when a server
has many. The trade-offs: each run is a new process (slower), runs count against the plan's
usage limits, and results move when Claude Code updates. Never compare an `api` run with a
`claude-code` run; both sides of one comparison always use the same backend.

Claude Code talks to `toolshift.replay`, a stand-in server with the snapshot's tools, so the
user's real server never runs. toolshift reads Claude Code's event stream and stops the
session as soon as the model calls a tool that isn't a setup tool: that call is the pick.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from .runner import MAX_SAID, RunResult
from .suite import Case, Suite

# Set by a Claude Code session this may be launched from; a child session must not see them.
PARENT_SESSION_VARS = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")
STREAM_LIMIT = 2 ** 24  # the init event lists every tool and can be long


def sweep_old_work_dirs(older_than: float = 3600) -> None:
    """Remove work folders earlier runs could not.

    On Windows, killing Claude Code leaves the stand-in server it started alive for a moment,
    still holding the run's folder, so that folder can outlive its run.
    """
    cutoff = time.time() - older_than
    for path in Path(tempfile.gettempdir()).glob("toolshift-*"):
        try:
            if path.is_dir() and path.stat().st_mtime < cutoff:
                shutil.rmtree(path, ignore_errors=True)
        except OSError:
            pass


def version(claude: str) -> str:
    try:
        out = subprocess.run([claude, "--version"], capture_output=True, text=True, timeout=30)
        return out.stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


class ClaudeCodeBackend:
    name = "claude-code"

    def __init__(self, claude: str | None = None, server_name: str = "toolshift",
                 timeout: float = 300):
        self.claude = claude or shutil.which("claude") or "claude"
        self.server_name = server_name
        self.timeout = timeout
        self.version = version(self.claude)
        sweep_old_work_dirs()

    def command(self, suite: Suite, case: Case, config: Path) -> list[str]:
        command = [
            self.claude, "-p", case.prompt,
            "--model", suite.model,
            "--effort", suite.effort,
            "--tools", "",                          # no built-in tools: only the server's
            "--strict-mcp-config", "--mcp-config", str(config),
            "--allowedTools", f"mcp__{self.server_name}",
            "--setting-sources", "project,local",   # keep the user's own plugins and hooks out
            "--no-session-persistence",
            "--output-format", "stream-json", "--verbose",
        ]
        if suite.system_prompt:
            command += ["--append-system-prompt", suite.system_prompt]
        return command

    async def run(self, suite: Suite, case: Case, snapshot: dict) -> RunResult:
        run = RunResult(case=case.id, outcome="fail")
        stubs = suite.stubs_for(case)
        # A folder still held by the stand-in server is left for the next sweep, not an error
        with tempfile.TemporaryDirectory(prefix=f"toolshift-{case.id}-",
                                         ignore_cleanup_errors=True) as work:
            spec = Path(work) / "spec.json"
            spec.write_text(json.dumps({
                "tools": snapshot["tools"],
                "instructions": snapshot.get("instructions"),
                "stubs": {name: [{"text": r.text, "when": r.when} for r in replies]
                          for name, replies in stubs.items()},
            }), encoding="utf-8")
            config = Path(work) / "mcp.json"
            config.write_text(json.dumps({"mcpServers": {self.server_name: {
                "command": sys.executable, "args": ["-m", "toolshift.replay", str(spec)],
            }}}), encoding="utf-8")

            env = {k: v for k, v in os.environ.items() if k not in PARENT_SESSION_VARS}
            errors = Path(work) / "stderr.txt"
            with errors.open("wb") as stderr:  # a file, so a chatty stderr can never block
                process = await asyncio.create_subprocess_exec(
                    *self.command(suite, case, config), cwd=work, env=env, limit=STREAM_LIMIT,
                    stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                    stderr=stderr,
                )
                try:
                    finished = await asyncio.wait_for(
                        self._watch(process, suite, case, set(stubs), run), self.timeout)
                    if not finished:
                        run.outcome = "error"
                        run.detail = ("Claude Code exited without a result: "
                                      + errors.read_text(errors="replace")[-300:].strip())
                except asyncio.TimeoutError:
                    run.outcome, run.detail = "error", f"timed out after {self.timeout:.0f}s"
                except Exception as exc:  # recorded and reported, never hidden
                    run.outcome, run.detail = "error", f"{type(exc).__name__}: {exc}"
                finally:
                    if process.returncode is None:
                        process.kill()
                    await process.wait()
        return run

    async def _watch(self, process: Any, suite: Suite, case: Case, stubbed: set[str],
                     run: RunResult) -> bool:
        """Read Claude Code's events until the pick, the turn limit, or the end of the session.

        Fills `run` and returns True, or returns False if the stream ended with no result.
        """
        prefix = f"mcp__{self.server_name}__"
        turns: list[str] = []          # assistant message ids, in order
        picked_in: str | None = None   # the message that held the pick
        picks: list[tuple[str, dict]] = []
        finished = False

        async for raw in process.stdout:
            try:
                event = json.loads(raw)
            except json.JSONDecodeError:
                continue
            kind = event.get("type")
            message = event.get("message") or {}

            if picked_in and not (kind == "assistant" and message.get("id") == picked_in):
                break  # the pick's message is complete: stop the session here

            if kind == "system" and event.get("subtype") == "init":
                status = {s.get("name"): s.get("status") for s in event.get("mcp_servers", [])}
                if status.get(self.server_name) != "connected":
                    run.outcome = "error"
                    run.detail = f"stand-in server did not connect ({status.get(self.server_name)})"
                    return True
            elif kind == "assistant":
                if message.get("id") not in turns:
                    turns.append(message.get("id"))
                for block in message.get("content") or []:
                    name = block.get("name", "") if block.get("type") == "tool_use" else ""
                    if name.startswith(prefix) and name[len(prefix):] not in stubbed:
                        picks.append((name[len(prefix):], block.get("input") or {}))
                        picked_in = message.get("id")
                if not picked_in and len(turns) > suite.max_turns:
                    run.detail = f"only setup tools were called in {suite.max_turns} turns"
                    finished = True
                    break
            elif kind == "result":
                usage = event.get("usage") or {}
                run.input_tokens = usage.get("input_tokens", 0) or 0
                run.output_tokens = usage.get("output_tokens", 0) or 0
                run.cache_read_tokens = usage.get("cache_read_input_tokens", 0) or 0
                run.cache_write_tokens = usage.get("cache_creation_input_tokens", 0) or 0
                if event.get("is_error") and not picks:
                    run.outcome = "error"
                    run.detail = f"Claude Code ended with {event.get('subtype')}: " \
                                 f"{str(event.get('result') or '')[:200]}"
                    return True
                if not picks:
                    run.said = str(event.get("result") or "")[:MAX_SAID]
                finished = True
                break

        if picked_in:
            finished = True  # the stream may end right after the pick's message
        if not finished:
            return False
        run.turns = len(turns)
        run.picks = [name for name, _ in picks]
        run.outcome = "pass" if case.passes(picks) else "fail"
        return True

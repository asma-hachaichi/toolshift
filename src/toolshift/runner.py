"""Ask the model each case's prompt and record which tool it picks.

Tools are never executed. Setup tools named in `stubs` get their canned reply, so the model
can move past them; the first call to any other tool is the model's pick and ends the run.
That keeps runs cheap, and means the job holding the API key never runs a server's code.

No server-side refusal fallback is configured on purpose: a fallback would quietly swap in
another model, and toolshift exists to measure one model's behavior. A refusal is recorded
as its own outcome instead.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from .snapshot import model_tools, system_prompt
from .suite import Case, StubReply, Suite

MAX_TOKENS = 16000
MAX_SAID = 1000  # characters kept of an answer that picked no tool
NO_STUB = '{"error": "toolshift: no stub reply matches these arguments"}'


@dataclass
class RunResult:
    case: str
    outcome: str  # "pass", "fail", "refusal" or "error"
    picks: list[str] = field(default_factory=list)  # the tools the model picked, in order
    turns: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    detail: str = ""
    said: str = ""  # what the model answered when it picked no tool

    @property
    def counted(self) -> bool:
        """Refusals and errors are reported, but not counted as right or wrong picks."""
        return self.outcome in ("pass", "fail")

    @property
    def first_pick(self) -> str:
        return self.picks[0] if self.picks else "(no tool)"


def stub_reply(replies: list[StubReply], args: dict) -> tuple[str, bool]:
    for reply in replies:
        if reply.matches(args):
            return reply.render(args), False
    return NO_STUB, True


def _add_usage(run: RunResult, usage: Any) -> None:
    run.input_tokens += getattr(usage, "input_tokens", 0) or 0
    run.output_tokens += getattr(usage, "output_tokens", 0) or 0
    run.cache_read_tokens += getattr(usage, "cache_read_input_tokens", 0) or 0
    run.cache_write_tokens += getattr(usage, "cache_creation_input_tokens", 0) or 0


def _describe(exc: BaseException) -> str:
    while getattr(exc, "exceptions", None):  # unwrap task groups to the real cause
        exc = exc.exceptions[0]
    return f"{type(exc).__name__}: {exc}"


async def run_once(llm: Any, suite: Suite, case: Case, tools: list[dict],
                   system: str | None) -> RunResult:
    """One run of one case. `llm` is an anthropic.AsyncAnthropic client, or a test double."""
    run = RunResult(case=case.id, outcome="fail")
    stubs = suite.stubs_for(case)
    messages: list[dict] = [{"role": "user", "content": case.prompt}]
    request: dict[str, Any] = {
        "model": suite.model,
        "max_tokens": MAX_TOKENS,
        "tools": tools,
        "output_config": {"effort": suite.effort},
        "cache_control": {"type": "ephemeral"},  # the tools and system prompt repeat every turn
    }
    if system:
        request["system"] = system

    try:
        for _ in range(suite.max_turns):
            response = await llm.messages.create(messages=messages, **request)
            run.turns += 1
            _add_usage(run, response.usage)
            if response.stop_reason == "refusal":
                run.outcome = "refusal"
                return run
            # Thinking blocks must go back unchanged, so the whole content is appended.
            messages.append({"role": "assistant", "content": response.content})
            if response.stop_reason == "pause_turn":
                continue

            calls = [b for b in response.content if getattr(b, "type", "") == "tool_use"]
            picks = [(c.name, dict(c.input)) for c in calls if c.name not in stubs]
            if picks or not calls:
                run.picks = [name for name, _ in picks]
                run.outcome = "pass" if case.passes(picks) else "fail"
                if not picks:
                    run.said = "\n".join(b.text for b in response.content
                                         if getattr(b, "type", "") == "text")[:MAX_SAID]
                return run

            # Only setup tools were called: answer them all in one message, then go on.
            results = []
            for call in calls:
                text, is_error = stub_reply(stubs[call.name], dict(call.input))
                results.append({"type": "tool_result", "tool_use_id": call.id,
                                "content": text, "is_error": is_error})
            messages.append({"role": "user", "content": results})

        run.detail = f"only setup tools were called in {suite.max_turns} turns"
        run.outcome = "pass" if case.passes([]) else "fail"
    except Exception as exc:  # recorded and reported, never hidden
        run.outcome = "error"
        run.detail = _describe(exc)
    return run


class ApiBackend:
    """Calls the Claude Messages API directly. Needs an API key; the default, and the one for CI."""

    name = "api"

    def __init__(self, llm: Any):
        self.llm = llm  # an anthropic.AsyncAnthropic client, or a test double

    async def run(self, suite: Suite, case: Case, snapshot: dict) -> RunResult:
        return await run_once(self.llm, suite, case, model_tools(snapshot),
                              system_prompt(snapshot, suite.system_prompt))


async def run_cases(backend: Any, suite: Suite, cases: list[Case], snapshot: dict,
                    repeats: int | dict[str, int],
                    concurrency: int = 8) -> dict[str, list[RunResult]]:
    """Every case `repeats` times (one number, or one per case id) against one snapshot's tools, at most `concurrency` at once.

    `backend` has `async run(suite, case, snapshot) -> RunResult`: ApiBackend, or
    ClaudeCodeBackend from `toolshift.claude_code`.
    """
    gate = asyncio.Semaphore(concurrency)

    async def one(case: Case) -> RunResult:
        async with gate:
            try:
                return await backend.run(suite, case, snapshot)
            except Exception as exc:  # one broken run is reported, never the end of the job
                return RunResult(case=case.id, outcome="error",
                                 detail=f"{type(exc).__name__}: {exc}")

    times = repeats if isinstance(repeats, dict) else {case.id: repeats for case in cases}
    jobs = [one(case) for case in cases for _ in range(times[case.id])]
    results: dict[str, list[RunResult]] = {case.id: [] for case in cases}
    for run in await asyncio.gather(*jobs):
        results[run.case].append(run)
    return results

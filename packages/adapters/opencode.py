"""OpenCode CLI adapter.

Fifth CLI on the same interface as ClaudeCodeAdapter / CodexAdapter /
KimiAdapter / CursorAdapter: one subprocess per turn, `-s <sessionID>` to carry
context.

Event mapping (verified against the OpenCode CLI by running it and by
reading its `run` command, which is the authority on what `--format json`
emits: `step_start`, `text`, `reasoning`, `tool_use`, `step_finish`, `error`):

    {"type":"step_start","sessionID":"ses_...","part":{"type":"step-start",...}}
    {"type":"text","sessionID":"ses_...","part":{"id":"prt_...","text":"OK",
     "time":{"start":...,"end":...}}}
    {"type":"reasoning","sessionID":"ses_...","part":{"id":"prt_...","text":"..."}}
    {"type":"tool_use","sessionID":"ses_...","part":{"type":"tool","tool":"read",
     "callID":"call-...","state":{"status":"completed","input":{"filePath":"..."},
     "output":"<whole file>","metadata":{...}}}}
    {"type":"step_finish","sessionID":"ses_...","part":{"type":"step-finish",
     "reason":"stop","tokens":{"input":N,"output":N,"reasoning":N,
     "cache":{"write":N,"read":N}},"cost":0}}
    {"type":"error","sessionID":"ses_...","error":{...}}

Three shapes differ from the other CLIs and drive the design here:

- **There is no result event.** Like Kimi, the stream simply ends, so the
  `result` AdapterEvent the rest of ANA expects is synthesized: the text the
  turn produced, the session id, and the token/cost totals.
- **Tokens arrive per step, not per turn.** A turn that calls tools emits one
  `step_finish` per step, so the counts are summed here. `tokens.total` is a
  running session figure rather than this turn's, so it is not used.
- **Reasoning is opt-in**: without `--thinking` the CLI drops reasoning parts
  entirely, so ANA asks for them and maps them to `reasoning` events.

A model is `provider/model` (`opencode/gpt-6-astra`), and the model half may
itself contain slashes (`omniroute/tapie/claude-opus-5`) — nothing here splits
a model name. Effort is appended as `#variant` in OpenCode 2.

OpenCode is an HTTP server with clients bolted on, including its own CLI — but
`opencode run --standalone` starts a private server for one turn, so it needs
no shared server credentials or port.

Auth is whatever the host `opencode providers` login wrote under the data
directory; `prepare_opencode_home` symlinks that file into a prepared HOME and
gives the subprocess its own session database so ANA's turns do not land in
the user's interactive session list. The database is also where a Console
(organization) login is kept, so that one is *not* shared by the symlink; an
operator who needs it can point OPENCODE_DB at the host database, which this
adapter passes through from the environment untouched. The CLI has no PreToolUse hook, so tool
calls are auto-approved with `--auto` (parity with the other CLIs' blanket
flags: without it the CLI *rejects* every permission request and the turn
stalls); the container boundary remains the enforcement point when workspace
containers are on.
"""
import asyncio
import json
import os
import signal
from functools import lru_cache
from typing import AsyncIterator, Optional

from packages.adapters.base import AdapterEvent, AgentAdapter, cli_tool_record


def default_executable() -> str:
    return os.environ.get("OPENCODE_EXECUTABLE") or "opencode"


@lru_cache(maxsize=1)
def opencode_available(executable: Optional[str] = None) -> bool:
    """Whether the OpenCode CLI is on PATH (or OPENCODE_EXECUTABLE)."""
    import shutil

    return shutil.which(executable or default_executable()) is not None


def _tokens_from_step(part: dict) -> dict[str, int]:
    """One `step-finish` part's token counts, under the snake_case names the
    rest of ANA already stores for Claude/Codex/Kimi/Cursor turns."""
    tokens = part.get("tokens") or {}
    cache = tokens.get("cache") or {}

    def _int(value) -> int:
        return int(value) if isinstance(value, (int, float)) else 0

    return {
        "input_tokens": _int(tokens.get("input")),
        "output_tokens": _int(tokens.get("output")),
        "reasoning_tokens": _int(tokens.get("reasoning")),
        "cache_read_input_tokens": _int(cache.get("read")),
        "cache_creation_input_tokens": _int(cache.get("write")),
    }


def _error_message(error) -> str:
    """The readable half of a `session.error` payload.

    The CLI itself prints `error.data.message` when there is one and falls back
    to `error.name`, so the same order is used here rather than dumping JSON at
    the user."""
    if isinstance(error, dict):
        data = error.get("data")
        if isinstance(data, dict) and data.get("message"):
            return str(data["message"])
        if error.get("name"):
            return str(error["name"])
        if error.get("message"):
            return str(error["message"])
    return str(error) if error else "opencode 오류"


class OpenCodeAdapter(AgentAdapter):
    """Wraps the `opencode run` CLI as a one-subprocess-per-turn adapter."""

    def __init__(
        self,
        workspace_dir: str,
        env: dict[str, str],
        executable: Optional[str] = None,
        model: Optional[str] = None,
        effort: Optional[str] = None,
        command_prefix: Optional[list[str]] = None,
        system_prompt: Optional[str] = None,
    ):
        self.workspace_dir = workspace_dir
        self.env = env
        self.executable = executable or default_executable()
        self.model = model
        # A `#variant` suffix is OpenCode's reasoning level, and which names a model
        # accepts is the model's own business (`opencode models --verbose`
        # lists each one's `variants`). An unknown name is rejected by the CLI,
        # which is why the routing editor only offers the discovered ones.
        self.effort = effort
        self.command_prefix = list(command_prefix or [])
        # No --append-system-prompt on a one-shot run, so the same instructions
        # ride in front of the prompt (Codex/Kimi/Cursor pattern).
        self.system_prompt = system_prompt
        self._process: Optional[asyncio.subprocess.Process] = None
        self._extra_args_prefix: list[str] = []

    def _build_args(
        self, prompt: str, session_id: Optional[str], *, stdin_prompt: bool = False,
    ) -> list[str]:
        args = [*self.command_prefix, self.executable, *self._extra_args_prefix]
        args += [
            "run",
            "--format",
            "json",
            # Auto-approve tool calls: non-interactive parity with
            # --dangerously-skip-permissions / --force on the other CLIs.
            # Without it the CLI answers its own permission prompts with
            # "reject" and the turn produces nothing.
            "--auto",
            # Reasoning parts are dropped entirely unless asked for.
            "--thinking",
            # V2 runs in cwd and uses an isolated server for each CLI turn.
            "--standalone",
        ]
        if self.model:
            args += ["--model", f"{self.model}#{self.effort}" if self.effort else self.model]
        if session_id:
            args += ["--session", session_id]
        text = (
            f"[시스템 지시]\n{self.system_prompt}\n\n{prompt}"
            if self.system_prompt
            else prompt
        )
        # After `--`, so a prompt that happens to start with a dash is a
        # message rather than an unknown flag. The CLI joins the positional
        # message and everything past `--` into one prompt.
        if not stdin_prompt:
            args += ["--", text]
        return args

    async def run_stream(
        self, prompt: str, session_id: Optional[str] = None
    ) -> AsyncIterator[AdapterEvent]:
        attempt = self._run_once(prompt, session_id)
        try:
            first = await anext(attempt)
        except StopAsyncIteration:
            return
        if (
            session_id
            and first.type == "error"
            and first.raw is None
            and "session not found" in first.text.lower()
        ):
            # OpenCode's session store can be replaced while ANA still holds
            # the old id. Its CLI rejects --session before producing any
            # events, so a fresh run is safe and can save the new id.
            await attempt.aclose()
            async for event in self._run_once(prompt, None):
                yield event
            return
        yield first
        async for event in attempt:
            yield event

    async def _run_once(
        self, prompt: str, session_id: Optional[str]
    ) -> AsyncIterator[AdapterEvent]:
        # Linux limits each argv string as well as the combined argv size.
        # Project state and worker reports can exceed that limit; OpenCode
        # accepts the same message over stdin without truncating its context.
        text = (
            f"[시스템 지시]\n{self.system_prompt}\n\n{prompt}"
            if self.system_prompt else prompt
        )
        args = self._build_args(prompt, session_id, stdin_prompt=True)
        resolved_session_id = session_id

        self._process = await asyncio.create_subprocess_exec(
            *args,
            cwd=self.workspace_dir,
            env=self.env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=10 * 1024 * 1024,
            start_new_session=True,
        )

        assert self._process.stdin is not None
        self._process.stdin.write(text.encode("utf-8"))
        # Closing flushes the write buffer and delivers EOF. Leaving stdin
        # open would make the CLI wait forever for the rest of the message.
        self._process.stdin.close()

        assert self._process.stdout is not None
        stderr_task = (
            asyncio.create_task(self._process.stderr.read())
            if self._process.stderr is not None
            else None
        )

        # There is no result event, so the turn's answer and its cost are
        # accumulated as the stream goes by.
        answer: list[str] = []
        totals = {
            "input_tokens": 0,
            "output_tokens": 0,
            "reasoning_tokens": 0,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
        }
        cost_usd = 0.0
        steps = 0
        # How much of each text/reasoning part has already been sent. The CLI
        # emits a part once its `time.end` is set, but a part is identified by
        # id and nothing promises it is emitted exactly once — so a repeat
        # yields only what is new instead of the whole paragraph twice.
        emitted: dict[str, int] = {}
        failed = False
        announced_model = False

        async for raw_line in self._process.stdout:
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            sid = event.get("sessionID") or resolved_session_id
            if sid:
                resolved_session_id = sid
            event_type = event.get("type")
            part = event.get("part") if isinstance(event.get("part"), dict) else {}

            if event_type == "step_start":
                # The JSON stream never names the model, so the one ANA asked
                # for is what it reports — honest, since an unknown name fails
                # the turn rather than being quietly substituted.
                if self.model and not announced_model:
                    announced_model = True
                    yield AdapterEvent(
                        type="model",
                        text=self.model,
                        session_id=resolved_session_id,
                        model=self.model,
                        raw=event,
                    )
                continue

            if event_type in ("text", "reasoning"):
                text = part.get("text") or ""
                if not text:
                    continue
                part_id = str(part.get("id") or "")
                already = emitted.get(part_id, 0) if part_id else 0
                if already >= len(text):
                    continue
                chunk = text[already:]
                if part_id:
                    emitted[part_id] = len(text)
                if event_type == "text":
                    answer.append(chunk)
                yield AdapterEvent(
                    type="text" if event_type == "text" else "reasoning",
                    text=chunk,
                    session_id=resolved_session_id,
                    raw=event,
                )
                continue

            if event_type == "step_finish":
                steps += 1
                for key, value in _tokens_from_step(part).items():
                    totals[key] += value
                step_cost = part.get("cost")
                if isinstance(step_cost, (int, float)):
                    cost_usd += float(step_cost)
                if part.get("reason") == "stop":
                    # The model has finished. A standalone server or its MCP
                    # children can keep the pipes open after this event; EOF
                    # is not the completion signal for a successful turn.
                    if stderr_task is not None:
                        stderr_task.cancel()
                        await asyncio.gather(stderr_task, return_exceptions=True)
                    try:
                        yield AdapterEvent(
                            type="result", text="".join(answer),
                            session_id=resolved_session_id, is_error=failed,
                            usage=dict(totals), cost_usd=cost_usd,
                        )
                    finally:
                        await self.terminate()
                    return
                continue

            if event_type == "error":
                failed = True
                yield AdapterEvent(
                    type="error",
                    text=_error_message(event.get("error")),
                    session_id=resolved_session_id,
                    is_error=True,
                    raw=event,
                )
                continue

            if event_type == "tool_use":
                # Recorded here, because there is nowhere else: OpenCode has no
                # PreToolUse hook, so the gate -- where every other tool record
                # in ANA comes from -- never sees these calls, and until
                # 2026-10-24 a turn's shell commands and file writes appeared
                # in no transcript at all.
                #
                # Only the arguments are kept. `state.output` is the tool's
                # whole result, a read's entire file among them, and a
                # transcript that carries one copy of every file the turn
                # looked at is the 1.9 MB problem the history endpoint was just
                # rebuilt to avoid.
                state = part.get("state") if isinstance(part.get("state"), dict) else {}
                tool_input = state.get("input")
                record = cli_tool_record(
                    "opencode", str(part.get("tool") or ""),
                    tool_input if isinstance(tool_input, dict) else {},
                    str(part.get("callID") or "") or None,
                )
                timing = state.get("time") if isinstance(state.get("time"), dict) else {}
                for source, target in (("start", "started_at_ms"), ("end", "ended_at_ms")):
                    if isinstance(timing.get(source), (int, float)):
                        record[target] = timing[source]
                yield AdapterEvent(
                    type="tool",
                    session_id=resolved_session_id,
                    raw={
                        "tool": record
                    },
                )
                continue

        stderr_bytes = await stderr_task if stderr_task is not None else b""
        return_code = await self._process.wait()

        if return_code != 0 and not failed:
            yield AdapterEvent(
                type="error",
                text=stderr_bytes.decode("utf-8", errors="replace")
                or f"opencode exited with code {return_code}",
                session_id=resolved_session_id,
                is_error=True,
            )
            return

        yield AdapterEvent(
            type="result",
            text="".join(answer),
            session_id=resolved_session_id,
            is_error=failed,
            # No step means no measurement: an empty usage dict would be read
            # as "this turn cost nothing", which is a different claim.
            usage=dict(totals) if steps else None,
            cost_usd=cost_usd if steps else None,
        )

    async def terminate(self) -> None:
        process = self._process
        if process is None:
            return
        # The CLI wrapper and its standalone/MCP children share these pipes.
        # Stopping only the wrapper can leave EOF and process.wait() blocked.
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        if process.returncode is None:
            try:
                await asyncio.wait_for(process.wait(), timeout=5)
            except asyncio.TimeoutError:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await process.wait()

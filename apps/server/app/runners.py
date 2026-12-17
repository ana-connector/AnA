"""Turns that outlive the browser tab that started them.

A turn used to belong to a WebSocket connection: the relay task, the gate token
and both CLI subprocesses were built per connection and torn down with it. So
switching workspaces — or closing the tab, or a dropped wifi connection — killed
the work in flight, and coming back showed an empty conversation. For an
orchestrator whose turns take minutes and fan out to sub-agents, that is the
wrong lifetime: the work belongs to the *conversation*, and a browser is one
thing that happens to be watching it.

A TurnRunner is that lifetime. It owns the queue, the relay task, the gate
session and the adapters for one thread, and a connection attaches to it and
detaches without stopping anything. While nobody is attached, frames are
buffered so a client that comes back mid-turn is shown what it missed rather
than a blank screen; the buffer is cleared when a turn ends, because from then
on the turn is in the database and history covers it.

Nothing here is a cache: a runner is closed when it has been idle and unwatched
for ANA_RUNNER_IDLE_SECONDS, which is what keeps an abandoned conversation from
holding a CLI subprocess and a gate token forever.
"""
import asyncio
import contextlib
import logging
import os
import time
import uuid
from collections import deque
from typing import Awaitable, Callable, Optional

from packages.governance.session import GateRegistry, GateSession
from packages.orchestrator.timeline import TurnTimeline, TurnTiming
from apps.server.app.graph import CLI_INSTRUCTIONS_VERSION

Sink = Callable[[dict], Awaitable[None]]

# Frames of the turn in flight, replayed to a client that attaches mid-turn.
# Bounded: a long turn with a chatty sub-agent fan-out can produce thousands,
# and the point is to show what is happening, not to reconstruct every delta.
MAX_BUFFERED_FRAMES = 800

# A frame of these types ends a turn. Its frames leave the replay buffer;
# prompts for turns still queued stay until they have a recorded result.
TURN_END_FRAMES = {"result", "error", "cancelled"}


def _buffer_frame(buffer: list[dict], frame: dict) -> None:
    if frame.get("type") == "prompt":
        buffer.clear()
    buffer.append(frame)
    if len(buffer) > MAX_BUFFERED_FRAMES:
        # Keep the original start even when a long turn overflows the buffer.
        first = int(buffer[0].get("type") == "prompt")
        del buffer[first : first + len(buffer) - MAX_BUFFERED_FRAMES]


def background_turns_enabled() -> bool:
    """ANA_BACKGROUND_TURNS=off restores the old lifetime — a turn dies with the
    connection that asked for it. The same escape hatch ANA_GOVERNANCE=off and
    ANA_MCP=off give their subsystems."""
    return os.environ.get("ANA_BACKGROUND_TURNS", "on").lower() != "off"


def idle_seconds() -> float:
    """How long a runner with nobody attached and nothing running is kept.

    Long enough to cover reading another conversation and coming back; short
    enough that an abandoned thread does not hold a subprocess all day."""
    try:
        return max(0.0, float(os.environ.get("ANA_RUNNER_IDLE_SECONDS", 900)))
    except ValueError:
        return 900.0


class TurnRunner:
    """One conversation's worker: a queue, a relay, and everything a turn needs.

    Created on the first connection for a thread and reused by every later one.
    `attach` adds a browser; `detach` removes it without stopping the work."""

    def __init__(
        self,
        *,
        thread_id: str,
        workspace_dir: str,
        workspace_name: str,
        gate_session: GateSession,
        gate_registry: GateRegistry,
        adapters: dict,
        config: dict,
        graph,
        before_turn: Optional[Callable[[], Awaitable[None]]] = None,
        container: bool = False,
        container_error: str = "",
        task_store: Optional[Callable[[str, str, dict], Awaitable[None]]] = None,
    ) -> None:
        self.thread_id = thread_id
        self.workspace_dir = workspace_dir
        self.workspace_name = workspace_name
        self.gate_session = gate_session
        self.gate_registry = gate_registry
        self.adapters = adapters
        self.config = config
        self.graph = graph
        self.before_turn = before_turn
        self.container = container
        self.container_error = container_error
        self.task_store = task_store
        self.client_id = ""
        self.task_states: dict[tuple[str, str], tuple] = {}

        self.queue: "asyncio.Queue[tuple[str, str, bool, str, float, bool, str]]" = asyncio.Queue()
        self._accepted_ids: set[str] = set()
        self._accepted_order: deque[str] = deque(maxlen=1024)
        self.buffer: list[dict] = []
        self.sinks: set[Sink] = set()
        self.cancel_requested = asyncio.Event()
        self.failed = asyncio.Event()
        self.current_turn_task: Optional[asyncio.Task] = None
        self.current_turn_agent: Optional[str] = None
        self.closed = False
        self._idle_since: Optional[float] = time.monotonic()
        # The gate reaches the browser through the runner, not through a socket:
        # an approval asked while nobody is attached is buffered and shown when
        # someone comes back, and answering it resolves the same pending future.
        gate_session.send = self.emit
        # A request can now be answered from somewhere other than this browser
        # (packages/remote). Whichever side answers first, the card has to come
        # off the other one.
        gate_session.on_resolved = self.request_resolved
        gate_session.workspace_name = workspace_name
        self.relay_task = asyncio.create_task(self._relay(), name=f"runner:{thread_id}")

    # --- what the browser sees -------------------------------------------

    @property
    def busy(self) -> bool:
        """Whether a turn is streaming or queued right now."""
        return (
            self.current_turn_task is not None and not self.current_turn_task.done()
        ) or not self.queue.empty()

    async def _record_tasks(self, frame: dict) -> None:
        project = getattr(self.gate_session, "project", None)
        card = frame.get("task") or {}
        task_id = str(card.get("id", "")).removeprefix("native:routed:")
        if project is not None and task_id in project.state["tasks"]:
            task = project.state["tasks"][task_id]
            metadata = {key: card[key] for key in ("workspace_id", "workspace_path", "branch", "runtime_id")
                        if card.get(key) and task.get(key) != card[key]}
            if metadata:
                task.update(metadata)
                await project.save()
        if self.task_store is None or not self.client_id:
            return
        tasks = frame.get("tasks", []) if frame.get("type") == "plan" else []
        if frame.get("verification"):
            task = frame["verification"]
            tasks = [*tasks, {"id": "verification", "title": "전체 검증",
                              "status": "error" if frame.get("is_error") else "done",
                              "verification": task}]
        if frame.get("type") == "subagent" and frame.get("task"):
            tasks = [frame["task"]]
        for task in tasks:
            if not task.get("id"):
                continue
            client_id = task.get("turn_client_id") or self.client_id
            key = (client_id, task["id"])
            if "status" not in task and key in self.task_states:
                continue
            status = (task.get("status") or "queued", task.get("workspace_id"),
                      task.get("error"), task.get("verification"), task.get("merge"))
            if self.task_states.get(key) == status:
                continue
            try:
                await self.task_store(self.thread_id, client_id, {**task, "status": status[0]})
            except Exception:
                # The live transcript still has to work during a database outage.
                logging.getLogger(__name__).exception("could not store task state")
            else:
                self.task_states[key] = status
                if len(self.task_states) > 500:
                    self.task_states.pop(next(iter(self.task_states)))

    async def emit(self, frame: dict) -> None:
        """Sends a frame to whoever is watching, and remembers it either way."""
        await self._record_tasks(frame)
        _buffer_frame(self.buffer, frame)
        if frame.get("type") in TURN_END_FRAMES:
            # The finished turn is in history. Prompts still in the queue are
            # not there yet, so keep them for a tab that reconnects between
            # turns. The oldest prompt belongs to the turn just finished.
            self.buffer = []
            # The same moment is the only one worth reporting to a phone: what
            # the agent finally said, once.
            if frame.get("type") == "result":
                await self.gate_registry.notify_turn_ended(
                    self.gate_session, frame.get("text") or ""
                )
        for sink in tuple(self.sinks):
            try:
                await sink(frame)
            except Exception:  # noqa: BLE001 - one dead tab must not stop the turn
                self.sinks.discard(sink)

    def attach(self, sink: Sink) -> list[dict]:
        """Adds a browser and returns the frames it missed.

        Every open tab sees pending questions. The gate accepts only the first
        answer, then broadcasts request_resolved to clear the other cards.
        """
        self.sinks.add(sink)
        self._idle_since = None
        return list(self.buffer)

    async def request_resolved(self, request_id: str, by: str) -> None:
        """A pending request is over, whoever ended it.

        Drops the buffered card so a reconnect does not bring it back, and
        tells the browser so a card someone answered from a phone stops asking
        for a decision that is already made."""
        self.discard_request(request_id)
        await self.emit(
            {
                "type": "request_resolved",
                "text": "",
                "session_id": None,
                "is_error": False,
                "request_id": request_id,
                "by": by,
            }
        )

    def discard_request(self, request_id: str) -> None:
        """An answered card must not return when the browser reconnects."""
        self.buffer = [
            frame for frame in self.buffer
            if not (frame.get("type") in ("approval_request", "question")
                    and frame.get("request_id") == request_id)
        ]

    def detach(self, sink: Sink) -> None:
        """The connection is gone. Nothing stops."""
        self.sinks.discard(sink)
        if not self.sinks and not self.busy:
            self._idle_since = time.monotonic()

    def idle_for(self) -> float:
        """Seconds with nobody attached and nothing to do, or 0 while in use."""
        if self.sinks or self.busy or self.gate_session.active_delegations:
            return 0.0
        if self._idle_since is None:
            self._idle_since = time.monotonic()
        return time.monotonic() - self._idle_since

    # --- turns ------------------------------------------------------------

    async def submit(self, prompt: str, agent: str, plan_mode: bool, client_id: str = "", *,
                     internal: bool = False, tier: str = "") -> bool:
        """Queues a turn. Queued rather than run inline, so concurrent messages
        are processed in order instead of interrupting the turn in flight."""
        if client_id in self._accepted_ids:
            return False
        if client_id:
            if len(self._accepted_order) == self._accepted_order.maxlen:
                self._accepted_ids.discard(self._accepted_order[0])
            self._accepted_order.append(client_id)
            self._accepted_ids.add(client_id)
        # The queue records submission time; the prompt frame records when
        # the work actually starts.
        self._idle_since = None
        await self.queue.put((prompt, agent, plan_mode, client_id or uuid.uuid4().hex, time.time(), internal, tier))
        await self.broadcast_queue()
        return True

    def queue_frame(self) -> dict:
        return {"type": "queue", "items": [
            {"text": prompt, "agent": agent, "client_id": ident, "started_at": started}
            for prompt, agent, _plan, ident, started, internal, _tier in self.queue._queue if not internal
        ]}

    async def broadcast_queue(self) -> None:
        frame = self.queue_frame()
        for sink in tuple(self.sinks):
            try:
                await sink(frame)
            except Exception:
                self.sinks.discard(sink)

    async def prioritize(self, client_id: str) -> bool:
        items = self.queue._queue
        selected = next((item for item in items if item[3] == client_id), None)
        if selected is None:
            return False
        items.remove(selected)
        items.appendleft(selected)
        # Never discard other queued requests, including between turns.
        if self.current_turn_task is not None and not self.current_turn_task.done():
            self.cancel_current()
        await self.broadcast_queue()
        return True

    def cancel_current(self) -> bool:
        """Stop the active turn without discarding queued prompts."""
        task = self.current_turn_task
        if task is None or task.done():
            return False
        self.cancel_requested.set()
        self.gate_registry.cancel_pending(self.gate_session)
        for agent_task in self.gate_session.native_agents.values():
            if (agent_task.get("status") == "running"
                    and not (self.gate_session.active_delegations
                             and str(agent_task.get("id", "")).startswith("native:routed:"))):
                agent_task.update(status="error", error="사용자가 중지함")
        task.cancel()
        return True

    async def _stop_adapters(self, *, keep_workers: bool = False) -> None:
        # An automatic turn's requested agent is "auto", while its actual
        # adapter is keyed by its CLI name. Workers have separate keys too.
        await asyncio.gather(
            *(adapter.terminate() for key, adapter in list(self.adapters.items())
              if not (keep_workers and key.startswith("worker/"))),
            return_exceptions=True,
        )

    async def _run_turn(self, prompt: str, agent: str, plan_mode: bool) -> None:
        # Session id continuity across turns comes from the checkpointed graph
        # state, not from anything held here — which is also why a turn can
        # outlive the connection that asked for it.
        if self.before_turn is not None:
            await self.before_turn()
        if getattr(self.gate_session, "project", None) is not None:
            context = await self.gate_session.project.prepare_turn(
                prompt, self.client_id, bool(self.config["configurable"].get("internal_turn"))
            )
            self.config["configurable"]["project_context"] = context
            # Project work runs through detached workers so the lead stays responsive.
            plan_mode = False
        timeline = TurnTimeline()
        self.gate_session.turn_generation += 1
        self.gate_session.timeline = timeline
        for agent_id, task in list(self.gate_session.native_agents.items()):
            if task.get("status") not in ("running", "queued", "waiting"):
                self.gate_session.native_agents.pop(agent_id, None)
        self.gate_session.pending_native_titles.clear()
        self.config["configurable"]["timeline"] = timeline
        self.config["configurable"]["native_agents"] = self.gate_session.native_agents
        try:
            snapshot = await self.graph.aget_state(self.config)
            values = snapshot.values or {}
            initial = self.config["configurable"].get("initial_worker") if not values else None
            if initial:
                agent = initial["agent"] if agent == "auto" else agent
            if self.config["configurable"].get("worker_branch"):
                plan_mode = False
            had_error = False
            async for event in self.graph.astream(
                {
                    "prompt": prompt,
                    "agent": agent,
                    "plan_mode": plan_mode,
                    "session_id": values.get("session_id") or (initial or {}).get("session_id"),
                    "session_ids": values.get("session_ids") or (
                        {initial["agent"]: initial["session_id"]} if initial and initial.get("session_id") else {}
                    ),
                    "last_agent": values.get("last_agent") or (initial or {}).get("agent"),
                    "instruction_version": values.get("instruction_version") or (
                        CLI_INSTRUCTIONS_VERSION if initial else None
                    ),
                    "response_text": "",
                },
                config=self.config,
                stream_mode="custom",
            ):
                had_error = had_error or event.get("type") == "error" or bool(event.get("is_error"))
                timing = self.config["configurable"].get("turn_timing")
                if timing is not None and event.get("type") in TURN_END_FRAMES and "duration_ms" not in event:
                    event = {**event, "duration_ms": timing.finish()}
                await self.emit(event)
            if getattr(self.gate_session, "project", None) is not None and not had_error:
                await self.gate_session.project.acknowledge()
        finally:
            self.gate_session.timeline = None
            self.config["configurable"].pop("timeline", None)
            self.config["configurable"].pop("native_agents", None)

    async def _relay(self) -> None:
        try:
            while not self.closed:
                prompt, agent, plan_mode, ident, _queued_at, internal, tier = await self.queue.get()
                timing = TurnTiming()
                self.client_id = ident
                self.config["configurable"].update(
                    client_id=ident, internal_turn=internal, tier=tier, turn_timing=timing,
                )
                self.gate_session.reporting_delegations = internal
                # Each turn is its own task so a cancel can stop that one turn
                # without killing the relay.
                started_event = asyncio.Event()

                async def run_after_announcement():
                    await started_event.wait()
                    await self._run_turn(prompt, agent, plan_mode)

                self.current_turn_task = asyncio.create_task(run_after_announcement())
                self.current_turn_agent = agent
                # So an audit row names the CLI that actually made the call.
                self.gate_session.current_agent = agent
                await self.emit({"type": "prompt", "text": prompt, "agent": agent,
                                 "client_id": ident, "started_at": timing.started_at,
                                 **({"internal": True} if internal else {})})
                await self.broadcast_queue()
                started_event.set()
                try:
                    await self.current_turn_task
                except asyncio.CancelledError:
                    if not self.cancel_requested.is_set():
                        raise  # the runner itself is being closed
                    self.cancel_requested.clear()
                    await self._stop_adapters(keep_workers=bool(self.gate_session.active_delegations))
                    for agent_task in self.gate_session.native_agents.values():
                        if agent_task.get("error") == "사용자가 중지함":
                            await self.emit({
                                "type": "subagent", "text": "", "session_id": None,
                                "is_error": True, "agent": agent_task.get("agent"),
                                "task": dict(agent_task),
                            })
                    await self.emit(
                        {
                            "type": "cancelled",
                            "duration_ms": timing.finish(),
                            "text": "",
                            "session_id": None,
                            "is_error": False,
                            "agent": agent,
                        }
                    )
                except Exception as exc:  # noqa: BLE001 - one broken turn must not strand the queue
                    await self.emit(
                        {
                            "type": "error",
                            "duration_ms": timing.finish(),
                            "text": str(exc),
                            "session_id": None,
                            "is_error": True,
                            "agent": agent,
                        }
                    )
                finally:
                    if self.current_turn_task is not None and not self.current_turn_task.done():
                        self.current_turn_task.cancel()
                    self.current_turn_task = None
                    self.current_turn_agent = None
                    self.config["configurable"].pop("turn_timing", None)
                    self.gate_session.reporting_delegations = False
                    if not self.busy and not self.sinks:
                        self._idle_since = time.monotonic()
                # A cancel aimed at the relay itself (close()) arrives while it
                # is awaiting the turn, so asyncio hands it to the turn task. A
                # turn that swallows it while finishing returns normally, and the
                # relay's own cancellation was then lost: it went back to the
                # queue and waited forever, and so did close() — which hung
                # server shutdown whenever a turn was just ending.
                current = asyncio.current_task()
                if current is not None and current.cancelling():
                    raise asyncio.CancelledError
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a failure outside a turn is fatal
            with contextlib.suppress(Exception):
                await self.emit(
                    {
                        "type": "error",
                        "text": str(exc),
                        "session_id": None,
                        "is_error": True,
                    }
                )
            self.failed.set()

    # --- teardown ---------------------------------------------------------

    async def close(self) -> None:
        """Stops the relay, kills every CLI subprocess, drops the gate token."""
        if self.closed:
            return
        self.closed = True
        self.sinks.clear()
        try:
            for delegation in list(self.gate_session.active_delegations):
                delegation.cancel()
            self.relay_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self.relay_task
            await self._stop_adapters()
            if self.gate_session.active_delegations:
                await asyncio.gather(
                    *list(self.gate_session.active_delegations), return_exceptions=True
                )
        finally:
            # Revoking the token must not depend on the teardown above getting
            # to its end. Every step there awaits, and a close that is itself
            # cancelled (server shutdown, a connection torn down mid-cleanup)
            # used to stop before this line — leaving a live gate token behind,
            # with `closed` already set so no later close would retry it.
            self.gate_registry.unregister(self.gate_session.token)


class RunnerRegistry:
    """The live runners, one per thread, plus the sweep that retires idle ones."""

    def __init__(self) -> None:
        self._runners: dict[str, TurnRunner] = {}
        self.external_frames: dict[str, list[dict]] = {}
        self._sweeper: Optional[asyncio.Task] = None

    def get(self, thread_id: str) -> Optional[TurnRunner]:
        runner = self._runners.get(thread_id)
        if runner is not None and (runner.closed or runner.failed.is_set()):
            # A runner whose relay died is not reusable: dropping it here means
            # the next connection builds a fresh one instead of attaching to
            # something that will never answer.
            self._runners.pop(thread_id, None)
            return None
        return runner

    def put(self, runner: TurnRunner) -> None:
        self._runners[runner.thread_id] = runner

    async def publish_external(self, thread_id: str, frame: dict) -> None:
        """Show a delegated worker in its branch conversation as it runs."""
        frames = self.external_frames.setdefault(thread_id, [])
        _buffer_frame(frames, frame)
        runner = self.get(thread_id)
        if runner is not None:
            await runner.emit(frame)
        if frame.get("type") in TURN_END_FRAMES:
            self.external_frames.pop(thread_id, None)

    async def drop(self, thread_id: str) -> None:
        runner = self._runners.pop(thread_id, None)
        if runner is not None:
            await runner.close()

    async def close_all(self) -> None:
        for thread_id in list(self._runners):
            await self.drop(thread_id)
        if self._sweeper is not None:
            self._sweeper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._sweeper
            self._sweeper = None

    def start_sweeper(self, interval: float = 60.0) -> None:
        if self._sweeper is None or self._sweeper.done():
            self._sweeper = asyncio.create_task(self._sweep(interval), name="runner-sweeper")

    async def _sweep(self, interval: float) -> None:
        while True:
            await asyncio.sleep(interval)
            limit = idle_seconds()
            for thread_id, runner in list(self._runners.items()):
                if runner.idle_for() >= limit:
                    await self.drop(thread_id)

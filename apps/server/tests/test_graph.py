import asyncio
from typing import AsyncIterator, Optional
from unittest.mock import Mock

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from apps.server.app.graph import CLI_INSTRUCTIONS_VERSION, build_graph
from packages.adapters.base import AdapterEvent, AgentAdapter
from packages.memory.conversation import load_conversation_context
from packages.memory.embeddings import EmbeddingModel
from packages.memory.rag import search_similar_turns, store_turn


class FakeAdapter(AgentAdapter):
    def __init__(self, prompts_seen: list[str]):
        self.prompts_seen = prompts_seen

    async def run_stream(
        self, prompt: str, session_id: Optional[str] = None
    ) -> AsyncIterator[AdapterEvent]:
        self.prompts_seen.append(prompt)
        yield AdapterEvent(type="text", text="hi there", session_id="cli-sid-1")
        yield AdapterEvent(type="result", text="hi there", session_id="cli-sid-1", cost_usd=0.01)

    async def terminate(self) -> None:
        return None


@pytest.mark.asyncio
async def test_graph_streams_events_and_persists_state(db_pool):
    embedding_model = EmbeddingModel()
    graph = build_graph(InMemorySaver())
    prompts_seen: list[str] = []
    adapter = FakeAdapter(prompts_seen)
    config = {
        "configurable": {
            "thread_id": "thread-1",
            "adapter": adapter,
            "pool": db_pool,
            "embedding_model": embedding_model,
            "transcript": Mock(),
        }
    }

    events = [
        chunk
        async for chunk in graph.astream(
            {"prompt": "hello", "session_id": None, "response_text": ""},
            config=config,
            stream_mode="custom",
        )
    ]

    assert {"type": "text", "text": "hi there"} in events
    assert any(e["type"] == "result" for e in events)

    state = await graph.aget_state(config)
    assert state.values["session_id"] == "cli-sid-1"

    stored = await search_similar_turns(db_pool, embedding_model, "hello", limit=1)
    assert stored[0]["prompt"] == "hello"
    assert stored[0]["response"] == "hi there"


@pytest.mark.asyncio
async def test_graph_prepends_similar_past_turns_to_the_prompt(db_pool):
    embedding_model = EmbeddingModel()
    await store_turn(
        db_pool, embedding_model,
        thread_id="unrelated", session_id=None,
        prompt="What's the capital of France?", response="Paris.",
        cost_usd=None,
    )

    graph = build_graph(InMemorySaver())
    prompts_seen: list[str] = []
    adapter = FakeAdapter(prompts_seen)
    config = {
        "configurable": {
            "thread_id": "thread-2",
            "adapter": adapter,
            "pool": db_pool,
            "embedding_model": embedding_model,
            "transcript": Mock(),
        }
    }

    async for _ in graph.astream(
        {"prompt": "What city is France's capital?", "session_id": None, "response_text": ""},
        config=config,
        stream_mode="custom",
    ):
        pass

    assert len(prompts_seen) == 1
    assert "Paris" in prompts_seen[0]
    assert "What city is France's capital?" in prompts_seen[0]

    # Regression pin (finding #6): the row stored for THIS turn must carry
    # the original prompt, not the "관련 과거 대화..."-prefixed augmented one
    # that was sent to the adapter above.
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT prompt FROM turns WHERE thread_id = %s ORDER BY id DESC LIMIT 1",
            ("thread-2",),
        )
        row = await cur.fetchone()
    assert row[0] == "What city is France's capital?"
    assert "관련 과거 대화" not in row[0]


@pytest.mark.asyncio
async def test_augmented_prompt_stays_bounded_even_with_a_huge_stored_response(db_pool):
    """Regression test for the RAG-augmented-prompt-exceeds-argv-limit bug:
    a matched past turn's `response` column is unbounded TEXT (a full agent
    reply can be huge -- this project already needed a 10MiB stdout reader
    limit for real long lines, see ClaudeCodeAdapter). Interpolating a
    match's full prompt/response with no cap risked exceeding Linux's
    MAX_ARG_STRLEN (131072 bytes) when the augmented prompt is passed to the
    `claude` CLI as a single argv element -- and since the oversized row
    would stay the nearest neighbor for future similar prompts, the failure
    was self-perpetuating. Mirrors this codebase's existing
    FAKE_CLAUDE_BIG_STDOUT_LINE pattern (apps/server/tests/fixtures/
    fake_claude.py) for proving a size cap actually works."""
    embedding_model = EmbeddingModel()
    huge_response = "x" * 200_000
    await store_turn(
        db_pool, embedding_model,
        thread_id="huge-thread", session_id=None,
        prompt="What's the capital of France?", response=huge_response,
        cost_usd=None,
    )

    graph = build_graph(InMemorySaver())
    prompts_seen: list[str] = []
    adapter = FakeAdapter(prompts_seen)
    config = {
        "configurable": {
            "thread_id": "thread-huge-query",
            "adapter": adapter,
            "pool": db_pool,
            "embedding_model": embedding_model,
            "transcript": Mock(),
        }
    }

    async for _ in graph.astream(
        {"prompt": "What city is France's capital?", "session_id": None, "response_text": ""},
        config=config,
        stream_mode="custom",
    ):
        pass

    assert len(prompts_seen) == 1
    # Well under Linux's MAX_ARG_STRLEN (131072 bytes) for a single argv
    # element, with generous headroom for multiple matches.
    assert len(prompts_seen[0]) < 5_000


@pytest.mark.asyncio
async def test_graph_state_survives_a_fresh_checkpointer_instance(db_pool):
    """Simulates a server restart: a brand new InMemorySaver would NOT
    survive this (it's process-local), so this test uses two separate
    build_graph() calls sharing the SAME checkpointer instance to prove
    thread-scoped state round-trips through it — the real AsyncPostgresSaver
    variant of this guarantee is covered by Task 5's lifespan test against
    real Postgres."""
    from langgraph.checkpoint.memory import InMemorySaver

    shared_checkpointer = InMemorySaver()
    embedding_model = EmbeddingModel()
    config = {"configurable": {"thread_id": "thread-3"}}

    graph_a = build_graph(shared_checkpointer)
    async for _ in graph_a.astream(
        {"prompt": "hi", "session_id": None, "response_text": ""},
        config={
            **config,
            "configurable": {
                **config["configurable"],
                "adapter": FakeAdapter([]),
                "pool": db_pool,
                "embedding_model": embedding_model,
                "transcript": Mock(),
            },
        },
        stream_mode="custom",
    ):
        pass

    graph_b = build_graph(shared_checkpointer)
    state = await graph_b.aget_state(config)
    assert state.values["session_id"] == "cli-sid-1"


FAILED_TURN_NOTICE = "요청을 완료하지 못했습니다. 서버 오류 기록을 확인해 주세요."


async def _stored_error(pool, prompt: str):
    """The failure reason the turn row keeps in its meta."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT meta->>'error' FROM turns WHERE prompt = %s ORDER BY id DESC LIMIT 1",
            (prompt,),
        )
        row = await cur.fetchone()
    return row[0] if row else None


class ErrorOnlyAdapter(AgentAdapter):
    """Yields only a type="error" AdapterEvent (no result) — simulates a
    non-zero CLI exit. Unlike RaisingAdapter below, this is a well-formed
    event, not a raised exception."""

    async def run_stream(
        self, prompt: str, session_id: Optional[str] = None
    ) -> AsyncIterator[AdapterEvent]:
        yield AdapterEvent(
            type="error", text="claude: command not found", session_id="poisoned-sid", is_error=True
        )

    async def terminate(self) -> None:
        return None


@pytest.mark.asyncio
async def test_error_only_turn_still_reaches_transcript_and_does_not_poison_session_id(db_pool):
    """Carries forward test_session_manager.py's two error-path guarantees
    (I1: a turn that ends in an error must still reach the transcript; I2:
    session_id is never adopted from anything but a "result" event) into
    graph.py's call_lead_agent, which has zero coverage of either despite
    reimplementing both."""
    embedding_model = EmbeddingModel()
    graph = build_graph(InMemorySaver())
    transcript = Mock()
    config = {
        "configurable": {
            "thread_id": "thread-error-only",
            "adapter": ErrorOnlyAdapter(),
            "pool": db_pool,
            "embedding_model": embedding_model,
            "transcript": transcript,
        }
    }

    async for _ in graph.astream(
        {"prompt": "hello error", "session_id": None, "response_text": ""},
        config=config,
        stream_mode="custom",
    ):
        pass

    # (a) transcript.append was called: the response is the notice the user
    # saw, and the CLI's own reason is kept beside it rather than lost.
    transcript.append.assert_called_once()
    _, kwargs = transcript.append.call_args
    assert kwargs["response"] == FAILED_TURN_NOTICE
    assert kwargs["error"] == "claude: command not found"
    assert kwargs["prompt"] == "hello error"

    # (b) a row was stored for that turn, and it remembers why it failed
    stored = await search_similar_turns(db_pool, embedding_model, "hello error", limit=1)
    assert stored[0]["prompt"] == "hello error"
    assert stored[0]["response"] == FAILED_TURN_NOTICE
    assert await _stored_error(db_pool, "hello error") == "claude: command not found"

    # (c) session_id is NOT poisoned by the error event's session_id
    state = await graph.aget_state(config)
    assert state.values["session_id"] is None


class RaisingAdapter(AgentAdapter):
    """run_stream raises immediately instead of yielding a well-formed
    type="error" event — the scenario the websocket layer's own
    RaisingAdapter test exercises one layer up."""

    async def run_stream(
        self, prompt: str, session_id: Optional[str] = None
    ) -> AsyncIterator[AdapterEvent]:
        raise RuntimeError("boom: adapter exploded")
        yield  # pragma: no cover

    async def terminate(self) -> None:
        return None


class PartialFailureAdapter(AgentAdapter):
    async def run_stream(self, prompt, session_id=None):
        yield AdapterEvent(type="text", text="partial answer")
        yield AdapterEvent(type="error", text="CLI crashed", is_error=True)

    async def terminate(self) -> None:
        return None


@pytest.mark.asyncio
async def test_partial_failed_answer_is_stored_before_notice(db_pool):
    graph = build_graph(InMemorySaver())
    transcript = Mock()
    config = {"configurable": {
        "thread_id": "thread-partial-failure", "adapter": PartialFailureAdapter(),
        "pool": db_pool, "embedding_model": EmbeddingModel(), "transcript": transcript,
    }}
    frames = [frame async for frame in graph.astream(
        {"prompt": "partial failure", "session_id": None, "response_text": ""},
        config=config, stream_mode="custom",
    )]

    expected = f"partial answer\n{FAILED_TURN_NOTICE}"
    assert any(frame["type"] == "error" for frame in frames)
    assert transcript.append.call_args.kwargs["response"] == expected
    assert transcript.append.call_args.kwargs["error"] == "CLI crashed"
    stored = await search_similar_turns(db_pool, EmbeddingModel(), "partial failure", limit=1)
    assert stored[0]["response"] == expected
    assert await _stored_error(db_pool, "partial failure") == "CLI crashed"


@pytest.mark.asyncio
async def test_mid_turn_exception_still_reaches_transcript_before_propagating(db_pool):
    """A raised exception from adapter.run_stream (as opposed to a
    type="error" event) must still produce a transcript/turns record before
    propagating -- previously the append/store_turn calls sat after the
    async-for loop entirely, so an exception lost both records."""
    embedding_model = EmbeddingModel()
    graph = build_graph(InMemorySaver())
    transcript = Mock()
    config = {
        "configurable": {
            "thread_id": "thread-raises",
            "adapter": RaisingAdapter(),
            "pool": db_pool,
            "embedding_model": embedding_model,
            "transcript": transcript,
        }
    }

    with pytest.raises(RuntimeError, match="boom"):
        async for _ in graph.astream(
            {"prompt": "hello raises", "session_id": None, "response_text": ""},
            config=config,
            stream_mode="custom",
        ):
            pass

    transcript.append.assert_called_once()
    _, kwargs = transcript.append.call_args
    assert kwargs["response"] == FAILED_TURN_NOTICE
    assert "boom" in kwargs["error"]
    assert kwargs["prompt"] == "hello raises"

    stored = await search_similar_turns(db_pool, embedding_model, "hello raises", limit=1)
    assert stored[0]["prompt"] == "hello raises"
    assert "boom" in await _stored_error(db_pool, "hello raises")


class NeverYieldsAdapter(AgentAdapter):
    """Simulates a client disconnect: the adapter is mid-await (e.g. waiting
    on the next chunk from the CLI subprocess) when the task is cancelled,
    before it has ever yielded an event."""

    async def run_stream(
        self, prompt: str, session_id: Optional[str] = None
    ) -> AsyncIterator[AdapterEvent]:
        await asyncio.sleep(10)
        yield AdapterEvent(type="text", text="never", session_id="sid-never")  # pragma: no cover

    async def terminate(self) -> None:
        return None


@pytest.mark.asyncio
async def test_cancelled_turn_before_any_output_does_not_log_empty_row(db_pool):
    """asyncio.CancelledError is a BaseException, not an Exception, so it
    is not caught by call_lead_agent's `except Exception` -- it passes
    straight into the `finally` block instead, exactly like every normal
    client-disconnect teardown does (websocket.py's relay_task.cancel()).
    Without a guard there, a turn cancelled before it produced any output
    would still write an empty-response row to the transcript/turns table,
    which -- since search_similar_turns has no relevance threshold --
    becomes retrievable "context" for later unrelated prompts."""
    embedding_model = EmbeddingModel()
    graph = build_graph(InMemorySaver())
    transcript = Mock()
    config = {
        "configurable": {
            "thread_id": "thread-cancelled",
            "adapter": NeverYieldsAdapter(),
            "pool": db_pool,
            "embedding_model": embedding_model,
            "transcript": transcript,
        }
    }

    async def consume():
        async for _ in graph.astream(
            {"prompt": "hello cancel", "session_id": None, "response_text": ""},
            config=config,
            stream_mode="custom",
        ):
            pass  # pragma: no cover

    task = asyncio.ensure_future(consume())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    transcript.append.assert_not_called()
    stored = await search_similar_turns(db_pool, embedding_model, "hello cancel", limit=1)
    assert stored == []


@pytest.mark.asyncio
async def test_total_cost_usd_accumulates_across_turns_in_the_same_thread(db_pool):
    """Finding #5: the roadmap doc and this plan's own Architecture section
    both specify that checkpointed graph state carries accumulated cost
    alongside session_id (relevant to the future circuit breaker's cost
    threshold), but GraphState never had the field. Two turns in the same
    thread, each costing 0.01 (FakeAdapter's hard-coded cost_usd), must sum
    to 0.02 in the persisted state -- not just reflect the latest turn."""
    embedding_model = EmbeddingModel()
    checkpointer = InMemorySaver()
    graph = build_graph(checkpointer)
    adapter = FakeAdapter([])
    config = {
        "configurable": {
            "thread_id": "thread-cost",
            "adapter": adapter,
            "pool": db_pool,
            "embedding_model": embedding_model,
            "transcript": Mock(),
        }
    }

    async for _ in graph.astream(
        {"prompt": "turn one", "session_id": None, "response_text": ""},
        config=config,
        stream_mode="custom",
    ):
        pass

    async for _ in graph.astream(
        {"prompt": "turn two", "session_id": None, "response_text": ""},
        config=config,
        stream_mode="custom",
    ):
        pass

    state = await graph.aget_state(config)
    assert state.values["total_cost_usd"] == pytest.approx(0.02)


@pytest.mark.asyncio
async def test_old_cli_session_is_replaced_once_after_instruction_change(db_pool):
    class RecordingAdapter(FakeAdapter):
        def __init__(self):
            super().__init__([])
            self.sessions = []

        async def run_stream(self, prompt, session_id=None):
            self.sessions.append(session_id)
            async for event in super().run_stream(prompt, session_id):
                yield event

    graph = build_graph(InMemorySaver())
    adapter = RecordingAdapter()
    config = {"configurable": {
        "thread_id": "instruction-upgrade",
        "adapter": adapter,
        "pool": db_pool,
        "embedding_model": EmbeddingModel(),
        "transcript": Mock(),
    }}

    async for _ in graph.astream(
        {"prompt": "old turn", "agent": "claude", "session_id": None},
        config=config, stream_mode="custom",
    ):
        pass
    assert (await graph.aget_state(config)).values["instruction_version"] == CLI_INSTRUCTIONS_VERSION

    await graph.aupdate_state(config, {
        "instruction_version": 0,
        "session_id": "old-cli-session",
        "session_ids": {"claude": "old-cli-session"},
        "last_agent": "claude",
    })
    for prompt in ("after upgrade", "next turn"):
        async for _ in graph.astream(
            {"prompt": prompt, "agent": "claude", "session_id": "old-cli-session"},
            config=config, stream_mode="custom",
        ):
            pass

    assert adapter.sessions == [None, None, "cli-sid-1"]
    assert "old turn" in adapter.prompts_seen[1]


@pytest.mark.asyncio
async def test_conversation_context_keeps_more_than_four_turns_and_restarts_after_compaction(db_pool):
    class RecordingAdapter(FakeAdapter):
        def __init__(self):
            super().__init__([])
            self.sessions = []

        async def run_stream(self, prompt, session_id=None):
            self.sessions.append(session_id)
            async for event in super().run_stream(prompt, session_id):
                yield event

    class FastEmbedding:
        def embed_one(self, _text):
            return [1.0, *([0.0] * 383)]

    embedding = FastEmbedding()
    thread = "portable-conversation"
    for index in range(6):
        await store_turn(
            db_pool, embedding, thread_id=thread, session_id=None,
            prompt=f"Saved detail {index}", response=f"Confirmed {index}", cost_usd=None,
        )
    adapter = RecordingAdapter()
    graph = build_graph(InMemorySaver())
    config = {"configurable": {
        "thread_id": thread, "adapter": adapter, "pool": db_pool,
        "embedding_model": embedding, "transcript": Mock(),
    }}
    await graph.ainvoke({"prompt": "Continue", "agent": "claude"}, config=config)
    assert all(f"Saved detail {index}" in adapter.prompts_seen[0] for index in range(6))
    assert adapter.sessions == [None]

    for index in range(7):
        await store_turn(
            db_pool, embedding, thread_id=thread, session_id=None,
            prompt=f"Long detail {index}", response="좋은 정보 " * 4800, cost_usd=None,
        )
    frames = [
        frame async for frame in graph.astream(
            {"prompt": "Continue after compaction", "agent": "claude"}, config=config, stream_mode="custom"
        )
    ]
    assert adapter.sessions == [None, None]
    assert "Earlier conversation (compressed excerpts)" in adapter.prompts_seen[-1]
    assert "Saved detail 0" in adapter.prompts_seen[-1]
    assert "Long detail 6" in adapter.prompts_seen[-1]
    context = [frame["context"] for frame in frames if frame["type"] == "context"][-1]
    assert context["compacted"] and context["summary_tokens"] > 0
    assert context["recent_tokens"] + context["summary_tokens"] <= context["limit"]

    restored = await load_conversation_context(db_pool, thread)
    assert restored.checkpoint_through > 0
    assert restored.meter() == context
    await graph.ainvoke({"prompt": "Continue once more", "agent": "claude"}, config=config)
    assert adapter.sessions[-1] == "cli-sid-1"


@pytest.mark.asyncio
async def test_native_context_overflow_retries_the_same_cli_with_conversation(db_pool):
    class OverflowAdapter(FakeAdapter):
        def __init__(self):
            super().__init__([])
            self.sessions = []

        async def run_stream(self, prompt, session_id=None):
            self.sessions.append(session_id)
            if session_id:
                yield AdapterEvent(type="error", text="context_length_exceeded", is_error=True)
                return
            async for event in super().run_stream(prompt, session_id):
                yield event

    adapter = OverflowAdapter()
    graph = build_graph(InMemorySaver())
    config = {"configurable": {
        "thread_id": "native-context-overflow", "adapter": adapter, "pool": db_pool,
        "embedding_model": EmbeddingModel(), "transcript": Mock(),
    }}
    await graph.ainvoke({"prompt": "Remember this detail", "agent": "claude"}, config=config)
    result = await graph.ainvoke({"prompt": "Continue", "agent": "claude"}, config=config)

    assert adapter.sessions == [None, "cli-sid-1", None]
    assert "Remember this detail" in adapter.prompts_seen[-1]
    assert result["response_text"] == "hi there"

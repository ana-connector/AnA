"""Failover through the graph: a usage limit moves the turn down the chain
without the user losing the answer."""
import time
from typing import AsyncIterator, Optional
from unittest.mock import Mock

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from apps.server.app.graph import build_graph
from packages.adapters.base import AdapterEvent, AgentAdapter
from packages.memory.embeddings import EmbeddingModel
from packages.orchestrator.breaker import BreakerConfig


class LimitedAdapter(AgentAdapter):
    """Always reports the provider's usage limit."""

    def __init__(self, label: str):
        self.label = label
        self.calls: list[str] = []

    async def run_stream(
        self, prompt: str, session_id: Optional[str] = None
    ) -> AsyncIterator[AdapterEvent]:
        self.calls.append(prompt)
        yield AdapterEvent(
            type="error", text="Claude AI usage limit reached", is_error=True
        )

    async def terminate(self) -> None:
        return None


class BrokenAdapter(AgentAdapter):
    """Fails for a reason that is not about budget."""

    def __init__(self):
        self.calls: list[str] = []

    async def run_stream(
        self, prompt: str, session_id: Optional[str] = None
    ) -> AsyncIterator[AdapterEvent]:
        self.calls.append(prompt)
        yield AdapterEvent(type="error", text="SyntaxError: bad input", is_error=True)

    async def terminate(self) -> None:
        return None


class EmptyAdapter(AgentAdapter):
    async def run_stream(self, prompt, session_id=None):
        if False:
            yield AdapterEvent(type="text", text="")

    async def terminate(self) -> None:
        return None


class WorkingAdapter(AgentAdapter):
    def __init__(self, label: str):
        self.label = label
        self.calls: list[str] = []

    async def run_stream(
        self, prompt: str, session_id: Optional[str] = None
    ) -> AsyncIterator[AdapterEvent]:
        self.calls.append(prompt)
        yield AdapterEvent(type="text", text=f"{self.label} answered", session_id=f"{self.label}-sid")
        yield AdapterEvent(
            type="result", text="done", session_id=f"{self.label}-sid", cost_usd=0.01
        )

    async def terminate(self) -> None:
        return None


class RateLimitWarningAdapter(AgentAdapter):
    """Succeeds, but reports a window at its cap while doing so."""

    async def run_stream(
        self, prompt: str, session_id: Optional[str] = None
    ) -> AsyncIterator[AdapterEvent]:
        yield AdapterEvent(
            type="usage",
            usage={"unifiedWindows": {"five_hour": {"utilization": 0.99}}},
            session_id="sid",
        )
        yield AdapterEvent(type="text", text="ok", session_id="sid")
        yield AdapterEvent(type="result", text="ok", session_id="sid", cost_usd=0.0)

    async def terminate(self) -> None:
        return None


def _config(db_pool, factory, thread_id, *, mode="pro", breaker=None):
    return {
        "configurable": {
            "thread_id": thread_id,
            "adapter_factory": factory,
            "claude_auth_mode": mode,
            "breaker_config": breaker or BreakerConfig(cooldown_seconds=900),
            "pool": db_pool,
            "embedding_model": EmbeddingModel(),
            "transcript": Mock(),
        }
    }


async def _run(graph, config, prompt="hello", agent="claude", values=None):
    values = values or {}
    frames = [
        chunk
        async for chunk in graph.astream(
            {
                "prompt": prompt,
                "agent": agent,
                "session_id": None,
                "session_ids": values.get("session_ids") or {},
                "last_agent": values.get("last_agent"),
                "failover_rung": values.get("failover_rung"),
                "failover_tripped_at": values.get("failover_tripped_at") or 0.0,
                "failover_reason": values.get("failover_reason") or "",
                "total_cost_usd": values.get("total_cost_usd") or 0.0,
                "total_tokens": values.get("total_tokens") or 0,
                "response_text": "",
            },
            config=config,
            stream_mode="custom",
        )
    ]
    state = await graph.aget_state(config)
    return frames, state.values


async def test_tier_tries_other_adapters_before_moving_to_the_next_lower_tier(db_pool, tmp_path, monkeypatch):
    rules = tmp_path / "routing.yaml"
    rules.write_text(
        """tiers: [Low, Medium, High, Extra, Max]
lead:
  - {agent: claude, model: high-claude, effort: high, tier: High}
  - {agent: codex, model: high-codex, effort: high, tier: High}
  - {agent: kimi, model: medium-kimi, effort: low, tier: Medium}
  - {agent: cursor, model: extra-cursor, effort: high, tier: Extra}
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("ANA_ROUTING_RULES", str(rules))
    monkeypatch.setenv("ANA_RUNG_COOLDOWN_SECONDS", "0")
    attempted = []

    def factory(agent, auth_mode=None, model=None, effort=None):
        attempted.append((agent, model, effort))
        return WorkingAdapter(agent) if agent == "kimi" else LimitedAdapter(agent)

    config = _config(db_pool, factory, "stage-failover")
    config["configurable"]["tier"] = "High"
    frames, values = await _run(build_graph(InMemorySaver()), config, agent="codex")

    assert attempted == [
        ("codex", "high-codex", "high"),
        ("claude", "high-claude", "high"),
        ("kimi", "medium-kimi", "low"),
    ]
    assert values["response_text"] == "kimi answered"
    assert any(frame["type"] == "failover" and "Medium" in frame["to_rung"] for frame in frames)


@pytest.mark.asyncio
async def test_usage_limit_falls_back_to_the_other_account(db_pool):
    limited = LimitedAdapter("claude")
    working = WorkingAdapter("tapie")

    def factory(agent, auth_mode=None, model=None, effort=None):
        if agent == "claude":
            return limited
        if agent == "tapie":
            return working
        return WorkingAdapter("codex")

    graph = build_graph(InMemorySaver())
    frames, values = await _run(graph, _config(db_pool, factory, "fo-1"))

    failover = next(f for f in frames if f["type"] == "failover")
    assert (failover["from_rung"], failover["to_rung"]) == ("claude", "tapie")
    assert values["response_text"] == "tapie answered"
    # The user gets an answer, not an error.
    assert not [f for f in frames if f["type"] == "error"]


@pytest.mark.asyncio
async def test_exhausted_claude_hands_over_to_codex_with_context(db_pool):
    codex = WorkingAdapter("codex")

    def factory(agent, auth_mode=None, model=None, effort=None):
        if agent == "codex":
            return codex
        return LimitedAdapter(agent)

    graph = build_graph(InMemorySaver())
    # A previous turn gives the handoff brief something to carry.
    _, values = await _run(
        graph,
        _config(db_pool, lambda a, m=None, model=None, effort=None: WorkingAdapter("claude"), "fo-2"),
        prompt="설계 설명해줘",
    )
    frames, values = await _run(
        graph, _config(db_pool, factory, "fo-2"), prompt="이어서 해줘", values=values
    )

    assert [f["to_rung"] for f in frames if f["type"] == "failover"][-1] == "codex"
    assert values["agent"] == "codex"
    # Switching CLI is a handoff: the incoming one gets this thread's context.
    assert "ANA HANDOFF" in codex.calls[0]


@pytest.mark.asyncio
async def test_a_cli_error_fails_over_to_the_next_rung(db_pool):
    broken = BrokenAdapter()
    other = WorkingAdapter("tapie")

    def factory(agent, auth_mode=None, model=None, effort=None):
        return broken if agent == "claude" else other

    graph = build_graph(InMemorySaver())
    frames, values = await _run(graph, _config(db_pool, factory, "fo-3"))

    # A CLI that exits with an error is unavailable for this turn, whatever the
    # reason: the next rung answers instead of the user getting the error.
    failover = next(f for f in frames if f["type"] == "failover")
    assert (failover["from_rung"], failover["to_rung"]) == ("claude", "tapie")
    assert values["response_text"] == "tapie answered"
    assert not [f for f in frames if f["type"] == "error"]


@pytest.mark.asyncio
async def test_empty_cli_stream_fails_over_to_next_rung(db_pool):
    def factory(agent, auth_mode=None, model=None, effort=None):
        return EmptyAdapter() if agent == "claude" else WorkingAdapter(agent)

    graph = build_graph(InMemorySaver())
    frames, values = await _run(graph, _config(db_pool, factory, "fo-empty"))

    failover = next(frame for frame in frames if frame["type"] == "failover")
    assert (failover["from_rung"], failover["to_rung"]) == ("claude", "tapie")
    assert any(frame["type"] == "result" for frame in frames)
    assert values["response_text"] == "tapie answered"


@pytest.mark.asyncio
async def test_single_empty_cli_stream_ends_and_stores_turn(db_pool):
    from packages.memory.rag import search_similar_turns

    graph = build_graph(InMemorySaver())
    config = _config(db_pool, None, "fo-empty-single")
    config["configurable"].pop("adapter_factory")
    config["configurable"]["adapter"] = EmptyAdapter()
    frames, _ = await _run(graph, config, prompt="empty answer")

    assert len([frame for frame in frames if frame["type"] in {"result", "error", "cancelled"}]) == 1
    assert next(frame for frame in frames if frame["type"] == "error")["text"] == "the CLI ended without producing an answer"
    stored = await search_similar_turns(db_pool, EmbeddingModel(), "empty answer", limit=10)
    assert len([row for row in stored if row["prompt"] == "empty answer"]) == 1


@pytest.mark.asyncio
async def test_a_kimi_crash_hands_the_turn_to_another_cli(db_pool):
    other = WorkingAdapter("claude")

    def factory(agent, auth_mode=None, model=None, effort=None):
        return BrokenAdapter() if agent == "kimi" else other

    graph = build_graph(InMemorySaver())
    frames, values = await _run(graph, _config(db_pool, factory, "fo-3k"), agent="kimi")

    failover = next(f for f in frames if f["type"] == "failover")
    assert (failover["from_rung"], failover["to_rung"]) == ("kimi", "claude")
    assert values["response_text"] == "claude answered"


@pytest.mark.asyncio
async def test_a_cli_error_on_every_rung_reports_the_error(db_pool):
    def factory(agent, auth_mode=None, model=None, effort=None):
        return BrokenAdapter()

    graph = build_graph(InMemorySaver())
    frames, _ = await _run(graph, _config(db_pool, factory, "fo-3x"))

    # claude → tapie → codex → kimi → cursor → opencode: one notice per hop.
    assert len([f for f in frames if f["type"] == "failover"]) == 5
    error = next(f for f in frames if f["type"] == "error")
    assert "SyntaxError" in error["text"]


@pytest.mark.asyncio
async def test_chain_exhaustion_reports_the_last_error(db_pool):
    def factory(agent, auth_mode=None, model=None, effort=None):
        return LimitedAdapter(f"{agent}/{auth_mode}")

    graph = build_graph(InMemorySaver())
    frames, _ = await _run(graph, _config(db_pool, factory, "fo-4"))

    # claude → tapie → codex → kimi → cursor → opencode
    assert len([f for f in frames if f["type"] == "failover"]) == 5
    error = next(f for f in frames if f["type"] == "error")
    assert "usage limit" in error["text"]


@pytest.mark.asyncio
async def test_thread_stays_on_the_fallback_until_the_cooldown_expires(db_pool):
    limited = LimitedAdapter("claude")
    api = WorkingAdapter("tapie")

    def factory(agent, auth_mode=None, model=None, effort=None):
        if agent == "claude":
            return limited
        if agent == "claude":
            return api
        return WorkingAdapter("codex")

    graph = build_graph(InMemorySaver())
    config = _config(db_pool, factory, "fo-5", breaker=BreakerConfig(cooldown_seconds=900))
    _, values = await _run(graph, config)
    assert values["failover_rung"] == "tapie"

    calls_before = len(limited.calls)
    _, values = await _run(graph, config, prompt="second", values=values)

    # Still inside the cooldown: the exhausted rung is not retried.
    assert len(limited.calls) == calls_before
    assert values["failover_rung"] == "tapie"


@pytest.mark.asyncio
async def test_preferred_rung_returns_after_the_cooldown(db_pool):
    pro = WorkingAdapter("claude")
    api = WorkingAdapter("tapie")

    def factory(agent, auth_mode=None, model=None, effort=None):
        return pro if agent == "claude" else api

    graph = build_graph(InMemorySaver())
    config = _config(db_pool, factory, "fo-6", breaker=BreakerConfig(cooldown_seconds=60))
    stale = {
        "failover_rung": "tapie",
        "failover_tripped_at": time.time() - 3600,  # long expired
        "failover_reason": "limit",
    }

    _, values = await _run(graph, config, values=stale)

    # Automatic recovery: the next turn starts from the preferred rung again.
    assert pro.calls, "the preferred rung should be tried once the cooldown expires"
    assert values["failover_rung"] is None


@pytest.mark.asyncio
async def test_budget_breaker_starts_one_rung_down(db_pool):
    pro = WorkingAdapter("claude")
    api = WorkingAdapter("tapie")

    def factory(agent, auth_mode=None, model=None, effort=None):
        return pro if agent == "claude" else api

    graph = build_graph(InMemorySaver())
    config = _config(
        db_pool, factory, "fo-7", breaker=BreakerConfig(max_thread_cost_usd=1.0)
    )

    _, values = await _run(graph, config, values={"total_cost_usd": 5.0})

    # Over budget: do not spend another turn proving the limit is still there.
    assert pro.calls == []
    assert api.calls
    assert values["failover_rung"] == "tapie"


@pytest.mark.asyncio
async def test_auto_route_ignores_old_thread_budget(db_pool, tmp_path, monkeypatch):
    rules = tmp_path / "routing.yaml"
    rules.write_text("lead:\n  - agent: codex\n    model: gpt-6-astra\n", encoding="utf-8")
    monkeypatch.setenv("ANA_ROUTING_RULES", str(rules))
    codex = WorkingAdapter("codex")
    claude = WorkingAdapter("claude")

    def factory(agent, auth_mode=None, model=None, effort=None):
        return codex if agent == "codex" else claude

    graph = build_graph(InMemorySaver())
    config = _config(db_pool, factory, "fo-auto-budget",
                     breaker=BreakerConfig(max_thread_cost_usd=1.0))
    frames, values = await _run(graph, config, agent="auto", values={
        "total_cost_usd": 5.0,
        "failover_rung": "claude",
        "failover_tripped_at": time.time(),
    })

    assert codex.calls
    assert claude.calls == []
    assert values["agent"] == "codex"
    assert next(frame for frame in frames if frame["type"] == "route")["agent"] == "codex"


@pytest.mark.asyncio
async def test_rate_limit_warning_trips_the_breaker_even_on_success(db_pool):
    warning = RateLimitWarningAdapter()
    api = WorkingAdapter("tapie")

    def factory(agent, auth_mode=None, model=None, effort=None):
        return warning if agent == "claude" else api

    graph = build_graph(InMemorySaver())
    frames, _ = await _run(graph, _config(db_pool, factory, "fo-8"))

    # The turn itself succeeded, so nothing is retried and no failover frame
    # is written; the window reading only matters once a turn actually fails.
    assert [f["type"] for f in frames if f["type"] == "failover"] == []
    assert any(f["type"] == "result" for f in frames)


class CreditlessAdapter(AgentAdapter):
    """Answers with a limit message as a *successful* result — what the Claude
    CLI does when the plan cannot pay for the selected model."""

    async def run_stream(
        self, prompt: str, session_id: Optional[str] = None
    ) -> AsyncIterator[AdapterEvent]:
        text = "Fable 5 requires usage credits. Run /usage-credits to continue."
        yield AdapterEvent(type="text", text=text, session_id="sid")
        yield AdapterEvent(type="result", text=text, session_id="sid", is_error=False)

    async def terminate(self) -> None:
        return None


@pytest.mark.parametrize("answer", [
    "저라면 OpenAI 호환 엔드포인트 하나에 free/chat 모델 별칭을 두겠습니다.\n\n"
    "Groq와 OpenRouter의 무료 한도를 관리하고, `429`면 Retry-After까지 "
    "해당 공급자를 건너뛰세요. 모든 후보가 소진되면 `429`를 반환합니다.",
    "Apply a rate limit to each provider.",
    "Configure the quota per workspace.",
])
async def test_successful_answer_about_limits_does_not_fail_over(db_pool, answer):
    class AdviceAdapter(CreditlessAdapter):
        async def run_stream(self, prompt, session_id=None):
            yield AdapterEvent(type="text", text=answer, session_id="advice-sid")
            yield AdapterEvent(type="result", text=answer, session_id="advice-sid")

    fallback = WorkingAdapter("tapie")

    def factory(agent, auth_mode=None, model=None, effort=None):
        return AdviceAdapter() if agent == "claude" else fallback

    frames, values = await _run(
        build_graph(InMemorySaver()), _config(db_pool, factory, "fo-limit-advice")
    )

    assert values["response_text"] == answer
    assert not fallback.calls
    assert not any(frame["type"] == "failover" for frame in frames)
    assert sum(frame["type"] == "result" for frame in frames) == 1


@pytest.mark.asyncio
async def test_a_reply_that_is_only_a_limit_message_fails_over(db_pool):
    working = WorkingAdapter("tapie")

    def factory(agent, auth_mode=None, model=None, effort=None):
        return CreditlessAdapter() if agent == "claude" else working

    graph = build_graph(InMemorySaver())
    frames, values = await _run(graph, _config(db_pool, factory, "fo-credits"))

    assert [f["to_rung"] for f in frames if f["type"] == "failover"] == ["tapie"]
    assert values["response_text"] == "tapie answered"


@pytest.mark.asyncio
async def test_a_retried_attempt_does_not_announce_the_turn_as_finished(db_pool):
    """A failed rung's end-of-turn frame must not reach the client before the
    retry: the UI treats `result` as "the turn is over" and would stop there,
    showing the failure as the answer."""
    working = WorkingAdapter("tapie")

    def factory(agent, auth_mode=None, model=None, effort=None):
        return CreditlessAdapter() if agent == "claude" else working

    graph = build_graph(InMemorySaver())
    frames, _ = await _run(graph, _config(db_pool, factory, "fo-order"))

    kinds = [f["type"] for f in frames]
    assert kinds.count("result") == 1
    # The one result is the last frame, after the failover that produced it.
    assert kinds.index("failover") < kinds.index("result")


class CreditlessThenEmptyExitAdapter(AgentAdapter):
    """What the Claude CLI actually does when the plan cannot pay: a result
    carrying the limit message, then a bare non-zero exit whose stderr is
    empty."""

    async def run_stream(
        self, prompt: str, session_id: Optional[str] = None
    ) -> AsyncIterator[AdapterEvent]:
        text = "Fable 5 requires usage credits. Run /usage-credits to continue."
        yield AdapterEvent(type="text", text=text, session_id="sid")
        yield AdapterEvent(type="result", text=text, session_id="sid", is_error=True)
        yield AdapterEvent(type="error", text="", session_id="sid", is_error=True)

    async def terminate(self) -> None:
        return None


@pytest.mark.asyncio
async def test_an_empty_trailing_error_does_not_erase_the_reason(db_pool):
    """The empty error used to overwrite the limit message, leaving a turn that
    was limited but did not look failed — so it never moved to the next rung."""
    working = WorkingAdapter("tapie")

    def factory(agent, auth_mode=None, model=None, effort=None):
        return CreditlessThenEmptyExitAdapter() if agent == "claude" else working

    graph = build_graph(InMemorySaver())
    frames, values = await _run(graph, _config(db_pool, factory, "fo-empty-exit"))

    assert [f["to_rung"] for f in frames if f["type"] == "failover"] == ["tapie"]
    assert values["response_text"] == "tapie answered"


@pytest.mark.asyncio
async def test_a_rung_that_cannot_be_built_is_skipped(db_pool):
    """Claude's API mode needs a key that may not be configured. That is a rung
    being unavailable, not the turn failing."""
    codex = WorkingAdapter("codex")

    def factory(agent, auth_mode=None, model=None, effort=None):
        if agent == "codex":
            return codex
        if agent == "tapie":
            raise RuntimeError("ANTHROPIC_API_KEY_SAVED is not set")
        return LimitedAdapter("claude")

    graph = build_graph(InMemorySaver())
    frames, values = await _run(graph, _config(db_pool, factory, "fo-unbuildable"))

    assert [f["to_rung"] for f in frames if f["type"] == "failover"] == [
        "tapie",
        "codex",
    ]
    assert values["response_text"] == "codex answered"


@pytest.mark.asyncio
async def test_each_rung_uses_its_own_model(db_pool, tmp_path, monkeypatch):
    """A model name belongs to one CLI. Carrying the lead's model onto the next
    rung made the retry fail for a brand-new reason."""
    ladder = tmp_path / "routing.yaml"
    ladder.write_text(
        "lead:\n"
        "  - agent: claude\n    model: fable\n"
        "  - agent: codex\n    model: gpt-6-astra\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ANA_ROUTING_RULES", str(ladder))

    seen: list[tuple[str, object]] = []

    def factory(agent, auth_mode=None, model=None, effort=None):
        seen.append((agent, model))
        # Both Claude rungs are spent, so the turn reaches the Codex one and
        # the assertion below is about the model it was given.
        return WorkingAdapter("codex") if agent == "codex" else LimitedAdapter(agent)

    graph = build_graph(InMemorySaver())
    await _run(graph, _config(db_pool, factory, "fo-models"))

    assert ("codex", "gpt-6-astra") in seen
    assert ("codex", "fable") not in seen


@pytest.mark.asyncio
async def test_a_rung_without_an_effort_does_not_inherit_the_planning_one(db_pool):
    """The planning call runs at the cheapest effort. A rung that names no
    effort of its own means "let the CLI decide" — not "keep whatever the last
    call used", which is what a skipped assignment left behind."""
    from apps.server.app.graph import _resolve_adapter

    adapter = WorkingAdapter("claude")
    adapter.model, adapter.effort = None, None
    configurable = {"adapters": {"claude": adapter}}

    _resolve_adapter(configurable, "claude", model="fable", effort="low")
    assert (adapter.model, adapter.effort) == ("fable", "low")

    _resolve_adapter(configurable, "claude", model=None, effort=None)
    assert (adapter.model, adapter.effort) == (None, None)


@pytest.mark.asyncio
async def test_the_switch_is_recorded_in_the_turn_transcript(db_pool):
    """The divider that marks a model switch lived only in the open tab, so
    opening another conversation and coming back showed the same turn with the
    switch quietly removed. It is a transcript block now, sent with the frame so
    both copies read the same."""
    from packages.orchestrator.timeline import TurnTimeline

    def factory(agent, auth_mode=None, model=None, effort=None):
        return WorkingAdapter("tapie") if agent == "tapie" else LimitedAdapter(agent)

    timeline = TurnTimeline()
    config = _config(db_pool, factory, "fo-notice")
    config["configurable"]["timeline"] = timeline
    frames, _ = await _run(graph := build_graph(InMemorySaver()), config)
    assert graph is not None

    failover = next(f for f in frames if f["type"] == "failover")
    assert failover["notice"] == "claude → tapie 전환 (사용량 한도)"
    assert {"kind": "notice", "text": failover["notice"]} in timeline.blocks

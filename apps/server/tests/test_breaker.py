"""Circuit breaker logic: what counts as a usage limit, and what to try next."""
import pytest

from packages.orchestrator.breaker import (
    BreakerConfig,
    BreakerState,
    Rung,
    build_chain,
    is_auth_failure,
    is_recoverable_failure,
    is_usage_limit,
    is_usage_limit_notice,
    next_rung,
    rate_limit_exceeded,
    thread_budget_exceeded,
)


@pytest.mark.parametrize(
    "text",
    [
        "Claude AI usage limit reached",
        "API Error: 429 Too Many Requests",
        "your credit balance is too low",
        "rate_limit_error",
        "Error: quota exceeded for this model",
        "server overloaded, try again",
        "five_hour_limit_exceeded",
        "weekly_limit_exceeded",
        "model_not_in_plan",
        "model_unavailable",
    ],
)
def test_usage_limit_texts_are_recognized(text):
    assert is_usage_limit(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "",
        "SyntaxError: invalid syntax",
        "file not found",
        "Command blocked by PreToolUse hook: ANA governance rule",
    ],
)
def test_ordinary_failures_are_not_usage_limits(text):
    # A wrong request must surface as an error, not silently cost a retry on
    # another provider.
    assert is_usage_limit(text) is False


@pytest.mark.parametrize("text", [
    "Fable 5 requires usage credits. Run /usage-credits to continue.",
    "Claude AI usage limit reached",
    "You've hit your session limit · resets 3:20am (UTC)",
    "You've reached your 5-hour limit. Resets at 12:00 UTC",
])
def test_standalone_successful_limit_notices(text):
    assert is_usage_limit_notice(text)


@pytest.mark.parametrize("text", [
    "Return HTTP 429 when the quota is exhausted.",
    "Use rate limits and Retry-After to select the next provider.",
    "Your credit balance is stored in the database.",
    'The CLI says "Claude AI usage limit reached" when its quota runs out.',
    "Fable 5 requires usage credits. Here is how to build a free alternative.",
    "API Error: 429 is an example response, not a live failure.",
])
def test_answers_about_limits_are_not_provider_notices(text):
    assert not is_usage_limit_notice(text)


@pytest.mark.parametrize("text", [
    "Failed to authenticate. API Error: 403 Claude Code가 일시정지되어 있습니다.",
    "API Error: 401 Unauthorized",
    "invalid API key",
])
def test_authentication_failures_can_switch_provider(text):
    assert is_auth_failure(text)
    assert is_recoverable_failure(text)


@pytest.mark.parametrize("text", [
    "Command blocked by PreToolUse hook: ANA governance rule",
    "API Error: 404 Not Found",
    "⚠ claude.ai connectors are disabled because another auth source is set",
])
def test_non_authentication_errors_do_not_switch_provider(text):
    assert not is_auth_failure(text)


def test_rate_limit_windows_at_the_threshold_count():
    usage = {"unifiedWindows": {"five_hour": {"utilization": 0.97}}}

    assert rate_limit_exceeded(usage, 0.95) is True


def test_rate_limit_below_threshold_does_not_trip():
    usage = {"unifiedWindows": {"five_hour": {"utilization": 0.4}}}

    assert rate_limit_exceeded(usage, 0.95) is False
    assert rate_limit_exceeded(None, 0.95) is False
    assert rate_limit_exceeded({"unifiedWindows": "nonsense"}, 0.95) is False


def test_any_exhausted_window_trips():
    usage = {
        "unifiedWindows": {
            "five_hour": {"utilization": 0.1},
            "seven_day": {"utilization": 0.99},
        }
    }

    assert rate_limit_exceeded(usage, 0.95) is True


def test_chain_tries_the_other_account_before_the_other_cli():
    chain = build_chain("tapie", None)

    # TAPIE and the subscription are the same CLI billed to different
    # accounts, so the other account is the cheapest escape; switching CLI
    # costs the conversation its session.
    assert [r.label for r in chain] == [
        "tapie", "claude", "codex", "kimi", "cursor", "opencode",
    ]


def test_chain_from_pro_mode():
    assert [r.label for r in build_chain("claude", "pro")] == [
        "claude",
        "tapie",
        "codex",
        "kimi",
        "cursor",
        "opencode",
    ]


def test_unspecified_claude_mode_does_not_repeat_pro():
    assert [r.label for r in build_chain("claude", None)] == [
        "claude", "tapie", "codex", "kimi", "cursor", "opencode",
    ]


def test_chain_from_codex_falls_back_to_claude():
    # Nothing to re-auth on the Codex side.
    assert [r.label for r in build_chain("codex", "pro")] == [
        "codex", "claude", "tapie", "kimi", "cursor", "opencode",
    ]


def test_chain_from_cursor_falls_back_to_other_clis():
    assert [r.label for r in build_chain("cursor", None)] == [
        "cursor", "claude", "tapie", "codex", "kimi", "opencode",
    ]


def test_chain_from_opencode_falls_back_to_other_clis():
    # OpenCode is many providers behind one CLI: a limit on the model a rung
    # named is not a limit the same CLI can route around on its own.
    assert [r.label for r in build_chain("opencode", None)] == [
        "opencode", "claude", "tapie", "codex", "kimi", "cursor",
    ]


def test_next_rung_skips_what_was_tried():
    chain = build_chain("claude", "api")

    assert next_rung(chain, ["claude"]).label == "tapie"
    assert next_rung(chain, ["claude", "tapie"]).label == "codex"
    assert next_rung(chain, ["claude", "tapie", "codex"]).label == "kimi"
    assert next_rung(chain, ["claude", "tapie", "codex", "kimi"]).label == "cursor"
    assert next_rung(chain, ["claude", "tapie", "codex", "kimi", "cursor"]).label == "opencode"
    assert next_rung(
        chain, ["claude", "tapie", "codex", "kimi", "cursor", "opencode"]
    ) is None


def test_breaker_state_expires_after_the_cooldown():
    state = BreakerState(rung_label="codex", tripped_at=1000.0, reason="limit")

    assert state.active(cooldown_seconds=900, now=1500.0) is True
    # Recovery is just the cooldown expiring — no probe, no scheduler.
    assert state.active(cooldown_seconds=900, now=2000.0) is False


def test_unset_breaker_state_is_never_active():
    assert BreakerState().active(cooldown_seconds=900, now=10.0) is False


def test_thread_budget_trips_on_cost_and_tokens():
    config = BreakerConfig(max_thread_cost_usd=1.0, max_thread_tokens=1000)

    assert thread_budget_exceeded(config, 1.5, 0) is not None
    assert thread_budget_exceeded(config, 0.0, 2000) is not None
    assert thread_budget_exceeded(config, 0.5, 500) is None


def test_config_reads_environment(monkeypatch):
    monkeypatch.setenv("ANA_MAX_THREAD_COST_USD", "2.5")
    monkeypatch.setenv("ANA_FAILOVER_COOLDOWN_SECONDS", "60")

    config = BreakerConfig.from_env()

    assert config.max_thread_cost_usd == 2.5
    assert config.cooldown_seconds == 60


def test_rung_label_without_auth_mode():
    assert Rung("codex").label == "codex"

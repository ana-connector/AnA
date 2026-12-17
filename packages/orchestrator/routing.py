"""Model routing.

Which model answers a turn is a budget question, not a content question: the
lead's job is the same whoever runs it, so the rule is "use the cheapest window
that still has room". The ladder lives in YAML (config/routing.yaml) so it can
be edited from the settings page without a restart.

A rung is a (CLI, model) pair plus the utilization at which ANA stops using it.
Utilization comes from the provider when it reports one and from ANA's own
token accounting otherwise — either way it is the same number the status bar
shows, so what the user sees is what the router used.
"""
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Optional

import yaml

from packages.orchestrator.handoff import AGENTS, DEFAULT_AGENT

AUTO = "auto"
LEAD = "lead"
WORKER = "worker"
DEFAULT_TIERS = ("Low", "Medium", "High", "Extra", "Max")

# Each CLI has its own vocabulary for how hard to think, and neither accepts
# the other's: `claude --effort` takes these five, while Codex takes a
# `model_reasoning_effort` config value. Validated at parse time so a typo in
# the settings editor is rejected there rather than killing a turn later.
EFFORTS = {
    "claude": ("low", "medium", "high", "xhigh", "max"),
    # Verified against the provider's own rejection, not the docs: asking for
    # "minimal" comes back as
    #   Unsupported value: 'minimal' is not supported with the 'gpt-6-sol'
    #   model. Supported values are: 'none', 'low', 'medium', 'high',
    #   'xhigh', and 'max'.
    # — a 400 that failed every Codex planning call while ANA reported the
    # CLI's unrelated stderr warning instead.
    "codex": ("none", "low", "medium", "high", "xhigh", "max"),
    # Kimi has no effort flag at all; ANA writes the level into the prepared
    # home's config.toml, which is why each level gets its own home.
    "kimi": ("low", "high", "max"),
    # AI Route models do not publish a common reasoning-variant vocabulary.
    "tapie": (),
    # Cursor takes effort inside a parameterized --model string when needed;
    # these names are accepted on a rung so the editor can store them, but the
    # adapter does not pass a separate --effort flag.
    "cursor": ("low", "medium", "high", "xhigh"),
    # OpenCode calls it a variant (`provider/model#variant`), and which ones exist is the
    # model's business rather than the CLI's: this is the union of the
    # `variants` keys over every model `opencode models --verbose` lists, so a
    # rung can store any of them. A variant the chosen model does not have is
    # rejected by that provider at turn time, not here.
    "opencode": ("none", "minimal", "low", "medium", "high", "xhigh", "max", "thinking"),
}

DEFAULT_RULES_PATH = Path(__file__).resolve().parents[2] / "config" / "routing.yaml"


@dataclass(frozen=True)
class Rung:
    agent: str
    model: Optional[str] = None
    # How hard the model should think on this rung. None means "whatever the
    # CLI defaults to", which is also what the environment's CLAUDE_EFFORT
    # gives when the ladder says nothing.
    effort: Optional[str] = None
    # Window name and the utilization at which this rung is considered spent.
    # None means "no limit": the last rung, where everything lands.
    window: Optional[str] = None
    limit: Optional[float] = None
    tier: str = ""

    @property
    def label(self) -> str:
        return f"{self.agent}/{self.model}" if self.model else self.agent


@dataclass(frozen=True)
class RoutingDecision:
    agent: str
    model: Optional[str] = None
    effort: Optional[str] = None
    reason: str = ""
    # True when the client named the agent and the ladder was not consulted.
    explicit: bool = False
    tier: str = ""

    @property
    def label(self) -> str:
        return f"{self.agent}/{self.model}" if self.model else self.agent


def _window_utilization(usage: Optional[dict], agent: str, window: str) -> float:
    """How much of `agent`'s `window` is spent, as 0..1. Unknown counts as 0:
    a rung nobody has measured yet is a rung with room."""
    if not usage:
        return 0.0
    windows = (usage.get(agent) or {}).get("windows") or []
    for entry in windows:
        if entry.get("key") == window or entry.get("label") == window:
            value = entry.get("utilization")
            return float(value) if isinstance(value, (int, float)) else 0.0
    return 0.0


def allowed_agents() -> set[str]:
    """The CLIs the settings page has left switched on.

    Imported lazily because settings.py reads this module for the rules path;
    and failures fall back to "everything", since a router that refuses to
    route because it could not read a preference file is worse than one that
    ignores the preference."""
    try:
        from packages.orchestrator.settings import enabled_agents

        allowed = set(enabled_agents())
        return allowed or set(AGENTS)
    except Exception:  # noqa: BLE001 - unreadable state directory, say
        return set(AGENTS)


class ModelLadder:
    def __init__(self, lead: list[Rung], workers: dict[str, list[Rung]], tiers=DEFAULT_TIERS):
        self.lead = lead or [Rung(agent=DEFAULT_AGENT)]
        self.workers = workers or {}
        self.tiers = tuple(tiers)

    @classmethod
    def from_yaml(cls, path: os.PathLike | str) -> "ModelLadder":
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict) or not isinstance(raw.get("lead"), list) or not raw["lead"]:
            raise ValueError("routing rules require a non-empty lead ladder")
        tiers = raw.get("tiers", list(DEFAULT_TIERS))
        if not isinstance(tiers, list) or not tiers or any(
            not isinstance(name, str) or not name.strip() or len(name.strip()) > 64 for name in tiers
        ):
            raise ValueError("tiers must contain at least one name of up to 64 characters")
        tiers = [name.strip() for name in tiers]
        if len(tiers) != len(set(tiers)):
            raise ValueError("tier names must be unique")
        ladder = cls(
            lead=_parse_rungs(raw.get("lead"), "lead"),
            workers={
                name: _parse_rungs(rungs, f"workers.{name}")
                for name, rungs in (raw.get("workers") or {}).items()
            },
            tiers=tiers,
        )
        for rungs in (ladder.lead, *ladder.workers.values()):
            if unknown := {rung.tier for rung in rungs if rung.tier and rung.tier not in tiers}:
                raise ValueError(f"unknown tiers: {', '.join(sorted(unknown))}")
        return ladder

    def rungs_for(self, role: str, preference: Optional[str] = None) -> list[Rung]:
        if role == LEAD:
            return self.lead
        by_name = self.workers.get(preference or "default") or self.workers.get("default")
        return by_name or self.lead

    def tier_candidates(
        self, tier: str, role: str, preference: str, usage: Optional[dict],
    ) -> list[Rung]:
        allowed = allowed_agents()
        if tier not in self.tiers:
            return []
        rungs = self.rungs_for(role)
        result = []
        for name in reversed(self.tiers[:self.tiers.index(tier) + 1]):
            candidates = [
                rung for rung in rungs
                if rung.tier == name and rung.agent in allowed
                and (rung.window is None or rung.limit is None
                     or _window_utilization(usage, rung.agent, rung.window) < rung.limit)
            ]
            result.extend(sorted(candidates, key=lambda rung: name == tier and rung.agent != preference))
        return result

    def delegation_routes(
        self, *, parent_tier: str, override: str, usage: Optional[dict],
        preference: str = AUTO, parent_agent: str = "",
        parent_model: Optional[str] = None, parent_effort: Optional[str] = None,
    ) -> tuple[str, list[Rung]]:
        """Use the shared ladder, starting on the same tier as the lead.

        When the caller names the lead's concrete route, that exact agent,
        model and effort comes first so a delegated worker is the same model
        as the lead. Lower tiers remain the fallback once its window is spent.
        """
        if override and override not in self.tiers:
            raise ValueError(f"「{override}」 단계가 라우팅 설정에 없습니다.")
        tier = override
        if not tier and parent_tier in self.tiers:
            tier = parent_tier
        allowed = allowed_agents()
        parent = None
        if not override and parent_agent and parent_agent in allowed:
            configured = next((
                rung for rung in self.lead
                if rung.agent == parent_agent and rung.model == parent_model
                and (not rung.tier or not tier or rung.tier == tier)
            ), None)
            if configured is not None:
                if (configured.window is None or configured.limit is None
                        or _window_utilization(usage, configured.agent, configured.window) < configured.limit):
                    parent = configured
            else:
                parent = Rung(agent=parent_agent, model=parent_model,
                              effort=parent_effort, tier=tier)
        rows = [rung for rung in self.lead if rung.agent in allowed]
        if tier:
            levels = self.tiers[:self.tiers.index(tier) + 1]
            candidates = self.tier_candidates(tier, LEAD, preference, usage)
            if parent is not None:
                candidates = [parent, *(rung for rung in candidates if rung != parent)]
            if candidates or override or any(rung.tier in levels for rung in self.lead):
                return tier, candidates
            # An older configuration may have no named rules at this level.
            # Its unassigned rules are still available through shared auto routing.
            rows = [rung for rung in rows if not rung.tier]
        if not rows:
            return tier, []
        if parent is not None:
            rows = [parent, *(rung for rung in rows if rung != parent)]
            return tier, rows
        preferred = next((index for index, rung in enumerate(rows) if rung.agent == preference), None)
        if preferred is not None and not tier:
            return tier, rows[preferred:]
        eligible = next((
            index for index, rung in enumerate(rows)
            if rung.window is None or rung.limit is None
            or _window_utilization(usage, rung.agent, rung.window) < rung.limit
        ), len(rows) - 1)
        return tier, rows[eligible:]

    def choose(
        self,
        role: str,
        usage: Optional[dict] = None,
        preference: Optional[str] = None,
    ) -> RoutingDecision:
        allowed = allowed_agents()
        rungs = [rung for rung in self.rungs_for(role, preference) if rung.agent in allowed]
        if not rungs:
            # Every rung on this ladder names a CLI that is switched off. The
            # turn still has to be answered, so it goes to a CLI that is on,
            # with no model: this ladder has nothing to say about which model
            # that CLI should use.
            fallback = next(
                (agent for agent in (DEFAULT_AGENT, *AGENTS) if agent in allowed), DEFAULT_AGENT
            )
            return RoutingDecision(agent=fallback, reason="래더의 CLI가 모두 꺼짐")
        for rung in rungs:
            if rung.window is None or rung.limit is None:
                return RoutingDecision(
                    agent=rung.agent,
                    model=rung.model,
                    effort=rung.effort,
                    reason="마지막 단계",
                    tier=rung.tier,
                )
            spent = _window_utilization(usage, rung.agent, rung.window)
            if spent < rung.limit:
                return RoutingDecision(
                    agent=rung.agent,
                    model=rung.model,
                    effort=rung.effort,
                    reason=f"{rung.window} {spent:.0%} < {rung.limit:.0%}",
                    tier=rung.tier,
                )
        last = rungs[-1]
        return RoutingDecision(
            agent=last.agent, model=last.model, effort=last.effort, reason="모든 단계 소진", tier=last.tier
        )


def _parse_rungs(raw, where: str) -> list[Rung]:
    rungs: list[Rung] = []
    tier_agents: set[tuple[str, str]] = set()
    for entry in raw or []:
        if not isinstance(entry, dict):
            continue
        agent = entry.get("agent")
        if agent not in AGENTS:
            raise ValueError(f"{where}: unknown agent {agent!r}")
        until = entry.get("until") or {}
        window = until.get("window")
        limit = until.get("utilization")
        effort = entry.get("effort") or None
        model = entry.get("model") or None
        tier = entry.get("tier") or ""
        if not isinstance(tier, str) or len(tier.strip()) > 64:
            raise ValueError(f"{where}: tier must be a name of at most 64 characters")
        tier = tier.strip()
        if tier and (tier, agent) in tier_agents:
            raise ValueError(f"{where}: each CLI can appear only once per tier ({tier}: {agent})")
        if tier:
            tier_agents.add((tier, agent))
        if agent == "tapie":
            # Existing TAPIE YAML may name Claude models, efforts and dollar
            # windows. AI Route has its own model catalog and credit limits.
            from packages.orchestrator.models import CLAUDE_MODELS
            if model in CLAUDE_MODELS:
                model = "airoute/auto"
            # Only explicitly named AI Route models can carry the new credit
            # thresholds; older TAPIE entries used the same window names for USD.
            if not str(entry.get("model") or "").startswith("airoute/"):
                window = None
                limit = None
            effort = None
        if effort is not None and effort not in EFFORTS.get(agent, ()):
            raise ValueError(
                f"{where}: {agent} has no effort level {effort!r} "
                f"(expected one of {', '.join(EFFORTS.get(agent, ()))})"
            )
        rungs.append(
            Rung(
                agent=agent,
                model=model,
                effort=effort,
                window=window if window else None,
                limit=float(limit) if isinstance(limit, (int, float)) else None,
                tier=tier,
            )
        )
    return rungs


@lru_cache(maxsize=4)
def _cached_ladder(path: str, mtime: float) -> ModelLadder:
    return ModelLadder.from_yaml(path)


def load_routing_table(path: os.PathLike | str | None = None) -> ModelLadder:
    """Re-reads the file whenever it changes: the point of YAML is editing it
    on a running system."""
    if path is None:
        # The settings editor seeds and writes this file. Reading the bundled
        # default here ignored every edit unless ANA_ROUTING_RULES was set.
        from packages.orchestrator.settings import routing_path

        path = routing_path()
    resolved = str(path)
    return _cached_ladder(resolved, os.stat(resolved).st_mtime_ns)


# What the planning call asks for. Cheap, but not the floor of the list:
# "none" turns reasoning off entirely, and the judgement being made — does
# this request need sub-agents, and which — is exactly the kind a model gets
# wrong without any.
PLANNING_EFFORT = {
    "claude": "low",
    "codex": "low",
    "kimi": "low",
    "tapie": None,
    "cursor": "low",
    "opencode": "low",
}


def planning_effort(agent: str) -> Optional[str]:
    """Effort for the planning call.

    Planning is a few lines of JSON deciding whether a request needs
    sub-agents, so it does not pay for deep reasoning on every turn.
    ANA_PLANNER_EFFORT overrides; a value the named CLI does not have is
    ignored rather than sent, because the provider answers an unknown level
    with a 400 that fails the turn."""
    levels = EFFORTS.get(agent, ())
    configured = os.environ.get("ANA_PLANNER_EFFORT")
    if configured and configured in levels:
        return configured
    preferred = PLANNING_EFFORT.get(agent)
    if preferred in levels:
        return preferred
    return levels[0] if levels else None


def model_for(agent: str, *, role: str = LEAD, preference: Optional[str] = None) -> Optional[str]:
    """The model this ladder pairs with `agent`.

    Used when the breaker moves a turn to another CLI: the model chosen for the
    rung that just failed means nothing to the next one ("fable" is not a Codex
    model), so each rung brings its own."""
    return settings_for(agent, role=role, preference=preference)[0]


def settings_for(
    agent: str, *, role: str = LEAD, preference: Optional[str] = None
) -> tuple[Optional[str], Optional[str]]:
    """`(model, effort)` for `agent` on this ladder — the pair travels together
    for the same reason the model does: an effort level is only meaningful
    next to the model it was chosen for."""
    for rung in load_routing_table().rungs_for(role, preference):
        if rung.agent == agent:
            return rung.model, rung.effort
    return None, None


def decide(
    requested_agent: Optional[str],
    *,
    role: str = LEAD,
    usage: Optional[dict] = None,
    preference: Optional[str] = None,
) -> RoutingDecision:
    """Resolves the (CLI, model) for one turn.

    A concrete agent from the client is honored — the UI keeps a manual
    override — but the model still comes from that agent's first rung, so an
    override picks the CLI without pinning a model nobody chose."""
    ladder = load_routing_table()
    # A CLI the settings page has switched off is not honored even when the
    # client names it: "off" is the stronger statement, and the alternative is
    # a turn that fails in a CLI the user asked ANA not to use.
    if requested_agent in AGENTS and requested_agent in allowed_agents():
        for rung in ladder.rungs_for(role, preference):
            if rung.agent == requested_agent:
                return RoutingDecision(
                    agent=rung.agent,
                    model=rung.model,
                    effort=rung.effort,
                    reason="사용자 지정",
                    explicit=True,
                    tier=rung.tier,
                )
        return RoutingDecision(agent=requested_agent, reason="사용자 지정", explicit=True)
    return ladder.choose(role, usage=usage, preference=preference)

"""Editable settings: the routing rules and the system prompt.

Both are things the user should be able to change without touching the repo or
restarting the server, so they live as files ANA owns under its state directory
and are read fresh on use.

The routing rules are YAML because they already were — the file the UI edits is
the same one `packages/orchestrator/routing.py` loads, so what the editor shows
is what the router runs.
"""
import os
from pathlib import Path
from typing import Optional

import yaml

from packages.adapters.env_builder import default_mode_from_settings
from packages.orchestrator.handoff import AGENTS, DEFAULT_AGENT
from packages.orchestrator.routing import DEFAULT_RULES_PATH, DEFAULT_TIERS, ModelLadder

SYSTEM_PROMPT_FILENAME = "system_prompt.txt"
ROUTING_FILENAME = "routing.yaml"
AUTH_MODE_FILENAME = "claude_auth_mode.txt"
AUTH_MODES = ("pro", "api")
GOVERNANCE_MODE_FILENAME = "governance_mode.txt"
# "normal" asks the user whatever config/governance.yaml says to ask about.
# "yolo" answers those approvals with "allow" on the user's behalf. Neither
# touches the `deny` rules, the secret scan, or workspace and sub-agent scope:
# what YOLO removes is the human from the loop, not the floor under it.
NORMAL_MODE = "normal"
YOLO_MODE = "yolo"
GOVERNANCE_MODES = (NORMAL_MODE, YOLO_MODE)
# Which CLIs ANA is allowed to use at all. Stored as the *disabled* ones, so a
# CLI added in a later version arrives switched on rather than silently
# missing from an older installation's file.
DISABLED_AGENTS_FILENAME = "disabled_agents.txt"


def state_dir() -> Path:
    path = Path(os.environ.get("ANA_STATE_DIR", os.path.expanduser("~/.ana")))
    path.mkdir(parents=True, exist_ok=True)
    return path


def routing_path() -> Path:
    """Where the *editable* routing rules live.

    ANA_ROUTING_RULES wins when set (that is what routing.py reads); otherwise
    the copy under the state directory is used, seeded from the repo's default
    on first read so the editor never starts empty."""
    configured = os.environ.get("ANA_ROUTING_RULES")
    if configured:
        return Path(configured)
    path = state_dir() / ROUTING_FILENAME
    if not path.exists() and DEFAULT_RULES_PATH.exists():
        path.write_text(DEFAULT_RULES_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    elif path.exists() and DEFAULT_RULES_PATH.exists():
        # Older ANA versions stored keyword/sticky rules at the same path.
        # The ladder would silently read them as an empty lead list and route
        # every turn to Claude. Keep a copy before moving to the new schema.
        try:
            current = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError:
            current = None
        if isinstance(current, dict) and "lead" not in current and (
            "default_agent" in current or "rules" in current
        ):
            backup = path.with_name("routing.legacy.yaml")
            if not backup.exists():
                backup.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
            path.write_text(DEFAULT_RULES_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    return path


def read_routing() -> str:
    path = routing_path()
    if path.exists():
        return path.read_text(encoding="utf-8")
    return DEFAULT_RULES_PATH.read_text(encoding="utf-8")


def write_routing(text: str) -> None:
    """Validated before it is stored: a rule file that fails to parse would
    otherwise take routing down on the next message, and the editor is exactly
    where a typo happens."""
    parsed = yaml.safe_load(text)
    if parsed is not None and not isinstance(parsed, dict):
        raise ValueError("routing rules must be a YAML mapping")
    # Round-trips through the real loader, so "it parsed" means "the router can
    # use it", not just "it was YAML".
    ModelLadder.from_yaml(_write_temp(text))
    routing_path().write_text(text, encoding="utf-8")


# What the settings UI writes above the rules it generates. The hand-written
# file this replaces carried a long explanation; a generated one cannot keep
# comments, so it says where it came from and what a rung means instead.
ROUTING_HEADER = """\
# Which model answers, by how much of its usage window is already spent.
#
# Written by the settings UI. Each rung names a CLI and a model; `until` is the
# utilization at which ANA leaves that rung for the next one. The last rung has
# no `until` -- it is where everything lands once the cheaper ones are spent.
# Editing takes effect on the next turn.
"""


def read_routing_structured() -> dict:
    """The ladder as data rather than text, for an editor that is not a text
    box. Unknown keys in the file are dropped, which is the same thing the
    router itself does with them."""
    raw = yaml.safe_load(read_routing()) or {}
    if not isinstance(raw, dict):
        raise ValueError("routing rules must be a YAML mapping")
    return {
        "tiers": raw.get("tiers", list(DEFAULT_TIERS)),
        "lead": _rung_dicts(raw.get("lead")),
        "workers": {
            str(name): _rung_dicts(rungs)
            for name, rungs in (raw.get("workers") or {}).items()
        },
    }


def write_routing_structured(data: dict) -> None:
    """Serializes the ladder and stores it through the same validation the
    text editor uses, so a form cannot write a file the router rejects."""
    document: dict = {"lead": _rung_yaml(data.get("lead"))}
    document["tiers"] = data.get("tiers") if data.get("tiers") is not None else read_routing_structured()["tiers"]
    workers = {
        str(name): _rung_yaml(rungs)
        for name, rungs in (data.get("workers") or {}).items()
    }
    if workers:
        document["workers"] = workers
    body = yaml.safe_dump(document, allow_unicode=True, sort_keys=False)
    write_routing(ROUTING_HEADER + "\n" + body)


def _rung_dicts(raw) -> list[dict]:
    rungs = []
    for entry in raw or []:
        if not isinstance(entry, dict) or not entry.get("agent"):
            continue
        until = entry.get("until") if isinstance(entry.get("until"), dict) else {}
        ai_route = entry["agent"] == "tapie"
        model = entry.get("model") or ""
        legacy_ai_route = ai_route and not model.startswith("airoute/")
        if ai_route:
            from packages.orchestrator.models import CLAUDE_MODELS
            if model in CLAUDE_MODELS:
                model = "airoute/auto"
        rungs.append(
            {
                "agent": str(entry["agent"]),
                "model": model,
                "effort": "" if ai_route else entry.get("effort") or "",
                **({"tier": entry["tier"]} if entry.get("tier") else {}),
                "window": "" if legacy_ai_route else until.get("window") or "",
                # None rather than 0: "no limit" and "leave immediately" are
                # different rungs, and 0 is a real threshold.
                "utilization": None if legacy_ai_route else until.get("utilization"),
            }
        )
    return rungs


def _rung_yaml(rungs) -> list[dict]:
    out = []
    for rung in rungs or []:
        if not isinstance(rung, dict) or not rung.get("agent"):
            continue
        entry: dict = {"agent": str(rung["agent"])}
        if rung.get("model"):
            entry["model"] = str(rung["model"])
        if rung.get("effort"):
            entry["effort"] = str(rung["effort"])
        if rung.get("tier"):
            entry["tier"] = rung["tier"]
        window = rung.get("window")
        utilization = rung.get("utilization")
        if window and isinstance(utilization, (int, float)):
            entry["until"] = {"window": str(window), "utilization": float(utilization)}
        out.append(entry)
    if not out:
        raise ValueError("a ladder needs at least one rung")
    return out


def _write_temp(text: str) -> Path:
    path = state_dir() / ".routing-check.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def auth_mode_path() -> Path:
    return state_dir() / AUTH_MODE_FILENAME


def read_auth_mode() -> str:
    """Which `~/.bashrc` billing mode the Claude CLI runs under —
    `use-claude-pro` (subscription) or `use-claude-api` (key + base URL).

    The roadmap put this in the UI as part of stage 3's secrets work ("웹 UI에서
    세션별로 override ... 정식 시크릿 관리 UI에 합쳐서 그때 함께 구현한다");
    until this existed, changing mode meant editing `.env` and restarting,
    which is precisely what that note said would stop being true. The file
    wins over the environment so a UI change outlives a container restart."""
    path = auth_mode_path()
    if path.exists():
        stored = path.read_text(encoding="utf-8").strip()
        if stored in AUTH_MODES:
            return stored
    return default_mode_from_settings()


def write_auth_mode(mode: str) -> None:
    if mode not in AUTH_MODES:
        raise ValueError(f"unknown auth mode: {mode!r}")
    auth_mode_path().write_text(mode, encoding="utf-8")


def governance_mode_path() -> Path:
    return state_dir() / GOVERNANCE_MODE_FILENAME


def _governance_mode_file() -> Path:
    """The same path, without creating the state directory.

    Reading the mode happens on *every tool call*, including ones whose state
    directory does not exist and cannot be created — a container whose
    ANA_STATE_DIR points somewhere unwritable. Creating a directory is not
    something a read should do, and doing it here turned an unwritable path
    into a failed tool call instead of a mode of "normal"."""
    return Path(os.environ.get("ANA_STATE_DIR", os.path.expanduser("~/.ana"))) / (
        GOVERNANCE_MODE_FILENAME
    )


def read_governance_mode() -> str:
    """Whether approvals still reach a human.

    Read per tool call rather than cached at startup, like the rule set itself:
    turning YOLO off has to take effect on the *next* call, not at the next
    restart — that is the whole reason a mode like this can be offered at all.

    The stored file wins over ANA_GOVERNANCE_MODE so a change made in the UI
    outlives a container restart; the environment variable is the deployment's
    starting position."""
    try:
        stored = _governance_mode_file().read_text(encoding="utf-8").strip().lower()
    except OSError:
        stored = ""  # no file yet, or a state directory this process cannot read
    if stored in GOVERNANCE_MODES:
        return stored
    configured = (os.environ.get("ANA_GOVERNANCE_MODE") or "").strip().lower()
    return configured if configured in GOVERNANCE_MODES else NORMAL_MODE


def write_governance_mode(mode: str) -> None:
    normalized = (mode or "").strip().lower()
    if normalized not in GOVERNANCE_MODES:
        raise ValueError(f"unknown governance mode: {mode!r}")
    governance_mode_path().write_text(normalized, encoding="utf-8")


def yolo() -> bool:
    """Whether the gate should approve on the user's behalf."""
    return read_governance_mode() == YOLO_MODE


def disabled_agents_path() -> Path:
    return state_dir() / DISABLED_AGENTS_FILENAME


def _disabled_agents_file() -> Path:
    """The same path without creating the state directory, for the same reason
    `_governance_mode_file` has one: this is read on the hot path."""
    return Path(os.environ.get("ANA_STATE_DIR", os.path.expanduser("~/.ana"))) / (
        DISABLED_AGENTS_FILENAME
    )


def read_disabled_agents() -> tuple[str, ...]:
    """CLIs the user has switched off, in AGENTS order.

    Read per decision rather than cached, like the governance mode: switching a
    CLI off has to take effect on the next turn, not at the next restart.
    ANA_DISABLED_AGENTS is the deployment's starting position (a CLI that is
    not installed in the image, say); the stored file wins over it so a change
    made in the UI outlives a restart.

    Names that are not CLIs ANA knows are dropped rather than rejected: this
    list outlives the version that wrote it, and a removed agent should not
    make the file unreadable."""
    try:
        stored = _disabled_agents_file().read_text(encoding="utf-8")
    except OSError:
        stored = None
    raw = stored if stored is not None else os.environ.get("ANA_DISABLED_AGENTS", "")
    names = {
        part.strip().lower()
        for part in raw.replace("\n", ",").split(",")
        if part.strip()
    }
    disabled = tuple(agent for agent in AGENTS if agent in names)
    # A malformed deployment value must not leave the router without a CLI.
    return disabled if len(disabled) < len(AGENTS) else tuple(
        agent for agent in disabled if agent != DEFAULT_AGENT
    )


def write_disabled_agents(agents) -> None:
    """Stores the switched-off CLIs.

    Raises on an unknown CLI or a list that would switch off every CLI."""
    names = [str(agent).strip().lower() for agent in (agents or []) if str(agent).strip()]
    unknown = [name for name in names if name not in AGENTS]
    if unknown:
        raise ValueError(f"unknown agent: {', '.join(sorted(unknown))}")
    ordered = [agent for agent in AGENTS if agent in set(names)]
    if len(ordered) == len(AGENTS):
        raise ValueError("at least one agent must remain enabled")
    disabled_agents_path().write_text("\n".join(ordered), encoding="utf-8")


def enabled_agents() -> tuple[str, ...]:
    """The CLIs ANA may route to right now, in AGENTS order."""
    off = set(read_disabled_agents())
    return tuple(agent for agent in AGENTS if agent not in off)


def agent_enabled(agent: str) -> bool:
    return agent not in set(read_disabled_agents())


def system_prompt_path() -> Path:
    return state_dir() / SYSTEM_PROMPT_FILENAME


def read_system_prompt() -> str:
    """Extra instructions appended to every agent's own system prompt. Empty by
    default: ANA should not put words in the agent's mouth unless asked."""
    path = system_prompt_path()
    return path.read_text(encoding="utf-8") if path.exists() else ""


def write_system_prompt(text: str) -> None:
    system_prompt_path().write_text(text or "", encoding="utf-8")


LEAD_INSTRUCTIONS = """\
You are the lead agent of the ANA orchestrator.

- Follow the user's requested execution mode. Do work directly when asked to
  avoid delegation and answer ordinary questions directly. Complete bounded
  single-agent investigations and changes directly. Use `delegate.run_task`
  for worker-only tools or when independent tasks benefit from parallel
  execution or isolation. Use native Agent/Task children only when explicitly
  requested.
- Delegate GitHub operations on repositories when they require worker-only tools.
- Inspect enough relevant code to choose direct execution or delegation.
  Give each worker the facts and acceptance criteria it needs. Avoid repeating
  an investigation already completed by another worker.
- For every delegated task, write a short Korean title for its task card.
  In the worker prompt, include the acceptance criteria, relevant uncommitted
  context (workers start from committed code), and the checks they should run.
  Pass the executable acceptance check as `verify` when one is available.
  Submit independent tasks together when possible.
- `delegate.run_task` normally returns a task ID while work continues. Confirm
  that it started and yield so the user can send other requests. ANA delivers
  the grouped completion report automatically. Skip polling and duplicate
  submissions. Inspect an existing ID only if the user asks for its status.
- ANA prepares worker commits on their branches. You own the integration:
  review successful worker changes, then merge ready branches yourself with
  `branch.merge_branch` using their reported workspace IDs, unless the user
  requested separate branches. Pass `retire=true` for completed worker branches
  to preserve their conversations and remove their checkouts after the merge.
  Verify the actual merge result and run the smallest independent check that
  covers the user's acceptance criteria. Preserve failed or conflicting branches.
- Carry out explicitly authorized follow-through, including merging or
  applying changes to the running container when requested and available.
  Check the result before reporting it. If blocked, state the concrete blocker
  and what remains. For retries, gather new evidence or change the approach.
- Output plan JSON only when ANA explicitly asks for a plan. Ordinary requests
  receive a normal answer after the work is done.
- **Write everything the user reads in Korean**: the final answer, task titles,
  and any question you ask. Everything a model reads — task instructions — in
  English, which is what the plan format asks for.
- Do not invent file contents or command output. If a claim materially affects
  the task or answer, verify it with a targeted check rather than a broad
  survey.
- Use the `ask_user` tool when you need the user themselves (only you can).
  Ask **only when the answer changes what gets built**: a fork in the
  requirements, a choice that is hard to undo, a value only they know. Do not
  ask what you could find out with tools — check it. Write questions in Korean.
"""

WORKER_INSTRUCTIONS = """\
You are an ANA sub-agent. Complete the assigned task within its scope. Commit
changes on the assigned branch and leave integration to the lead. Run the
relevant checks and report the outcome, any commit SHA, and
failed or unrun checks briefly in English.
"""


DEFAULT_COMMIT_CO_AUTHOR = "AnA <holy9unjinx@gmail.com>"

# CLIs inject these even when the prompt forbids extra trailers. Named so
# the model can delete the exact line, and so tests can lock the wording.
CURSOR_VENDOR_TRAILER = "Co-authored-by: Cursor <cursoragent@cursor.com>"
_VENDOR_TRAILER_RULE = (
    "Strip any other Co-Authored-By / Co-authored-by line, including the "
    f"Cursor CLI's `{CURSOR_VENDOR_TRAILER}` and the Claude CLI's "
    "`Co-Authored-By: Claude …`. Those CLIs inject them even when this "
    "prompt forbids extra trailers; delete the injected line so it never "
    "lands in history."
)


def commit_co_author_trailer() -> str:
    """The one co-author line every agent's commits carry, or "" for none.

    One identity for the orchestrator rather than one per CLI: the Claude CLI
    signs as whichever model ran, Codex and Kimi sign nothing, and a history
    signed four different ways says nothing about who did the work.
    `ANA_COMMIT_CO_AUTHOR` overrides it; set it empty to add no trailer."""
    co_author = os.environ.get("ANA_COMMIT_CO_AUTHOR", DEFAULT_COMMIT_CO_AUTHOR).strip()
    return f"Co-Authored-By: {co_author}" if co_author else ""


def _commit_rule() -> str:
    trailer = commit_co_author_trailer()
    if trailer:
        return (
            "When you create a git commit, end the message with this exact trailer "
            f"line and add no other Co-Authored-By lines:\n{trailer}\n"
            f"{_VENDOR_TRAILER_RULE}"
        )
    return (
        "When you create a git commit, add no Co-Authored-By lines. "
        f"{_VENDOR_TRAILER_RULE}"
    )


def system_prompt_for(agent: str, role: str = "lead") -> Optional[str]:
    """The prompt as each CLI takes it.

    Claude has a flag for exactly this (`--append-system-prompt`). Codex has no
    equivalent for a one-shot run, so the caller prepends it to the prompt
    instead — same words, different delivery.

    The role instructions come first and the user's configured prompt after:
    what the lead may do is a fact about this system, not a preference to be
    overridden by accident."""
    parts = [LEAD_INSTRUCTIONS if role == "lead" else WORKER_INSTRUCTIONS]
    commit_rule = _commit_rule()
    if commit_rule:
        parts.append(commit_rule)
    configured = read_system_prompt().strip()
    if configured:
        parts.append(configured)
    return "\n\n".join(parts)


def apply_workspace_prompt(adapter, prompt: str) -> None:
    """Refresh the workspace instructions on an adapter reused across turns."""
    if not hasattr(adapter, "system_prompt"):
        return
    if not hasattr(adapter, "_ana_base_system_prompt"):
        adapter._ana_base_system_prompt = adapter.system_prompt
    base = adapter._ana_base_system_prompt or ""
    extra = prompt.strip()
    adapter.system_prompt = f"{base}\n\n[WORKSPACE INSTRUCTIONS]\n{extra}" if extra else base

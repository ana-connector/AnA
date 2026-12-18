"""A portable conversation context shared by ANA's CLI adapters."""

from collections import deque
from dataclasses import dataclass, field

# This budgets ANA's conversation text, independently of model-specific system
# prompts and tool output. A byte-based estimate works across CLI tokenizers
# and leaves room for native session history, system prompts and tool results.
CONTEXT_LIMIT = 32_000
_RECENT_TARGET = 24_000
_SUMMARY_TARGET = 6_000
_ELLIPSIS = "\n...\n"


def estimate_tokens(text: str) -> int:
    return (len(text.encode("utf-8")) + 2) // 3


def _excerpt(text: str, tokens: int) -> str:
    data = text.encode("utf-8")
    length = tokens * 3
    if len(data) <= length:
        return text
    head = (length - len(_ELLIPSIS)) // 2
    tail = length - len(_ELLIPSIS) - head
    return data[:head].decode("utf-8", "ignore") + _ELLIPSIS + data[-tail:].decode("utf-8", "ignore")


@dataclass
class ConversationContext:
    through: int = 0
    summary: str = ""
    recent: deque[tuple[int, str, int]] = field(default_factory=deque)
    recent_tokens: int = 0
    shortened_through: int = 0
    checkpoint_through: int = 0

    def add(self, turn_id: int, agent: str, prompt: str, response: str) -> None:
        text = f"User: {prompt}\n{agent}: {response}\n\n"
        tokens = estimate_tokens(text)
        if tokens > _RECENT_TARGET:
            self.shortened_through = turn_id
            text = (
                f"User: {_excerpt(prompt, 2_000)}\n"
                f"{agent}: {_excerpt(response, 22_000)}\n\n"
            )
            tokens = estimate_tokens(text)
        self.recent.append((turn_id, text, tokens))
        self.recent_tokens += tokens
        self.compact()

    def compact(self, request: str = "", *, budget: int = CONTEXT_LIMIT) -> None:
        # Leave room for the current request when possible. The request itself
        # always goes to the CLI in full.
        limit = max(0, budget - estimate_tokens(request))
        if self.recent_tokens + estimate_tokens(self.summary) <= limit:
            return
        summary_target = min(_SUMMARY_TARGET, limit)
        target = min(_RECENT_TARGET, max(0, limit - summary_target))
        excerpts = []
        while self.recent and self.recent_tokens > target:
            self.through, text, tokens = self.recent.popleft()
            self.recent_tokens -= tokens
            excerpts.append(_excerpt(text.strip(), 240))
        combined = "\n\n".join(part for part in (self.summary, *excerpts) if part)
        self.summary = _excerpt(combined, summary_target) if summary_target else ""

    def attach(self, request: str) -> str:
        # Augmented requests include project state and worker reports that
        # were not present when the conversation was first loaded.
        self.compact(request)
        if not self.recent and not self.summary:
            return request
        sections = ["[ANA HANDOFF] Conversation history for reference. Follow the current request."]
        if self.summary:
            sections.append(f"Earlier conversation (compressed excerpts):\n{self.summary}")
        if self.recent:
            sections.append("Recent conversation:\n" + "".join(text for _, text, _ in self.recent).rstrip())
        sections.append(f"Current request: {request}")
        return "\n\n".join(sections)

    def meter(self, *, request: str = "") -> dict:
        return {
            "limit": CONTEXT_LIMIT,
            "recent_tokens": self.recent_tokens,
            "summary_tokens": estimate_tokens(self.summary),
            "request_tokens": estimate_tokens(request),
            "compacted": bool(self.summary or self.shortened_through),
        }


async def load_conversation_context(pool, thread_id: str) -> ConversationContext:
    async with pool.connection() as conn:
        # A named cursor fetches existing long threads in batches. Only the
        # bounded working set is held as the history is folded into context.
        checkpoint = await conn.execute(
            """
            SELECT meta->'context_checkpoint'
            FROM turns WHERE thread_id = %s AND meta ? 'context_checkpoint'
            ORDER BY id DESC LIMIT 1
            """,
            (thread_id,),
        )
        row = await checkpoint.fetchone()
        saved = row[0] if row else {}
        checkpoint_through = saved.get("through", 0)
        context = ConversationContext(
            through=checkpoint_through, summary=saved.get("summary", ""),
            checkpoint_through=checkpoint_through,
        )
        async with conn.cursor(name="ana_conversation_context") as cursor:
            await cursor.execute(
                """
                SELECT id, agent,
                       CASE WHEN length(prompt) > 6000
                            THEN left(prompt, 3000) || E'\\n...\\n' || right(prompt, 3000)
                            ELSE prompt END,
                       CASE WHEN length(response) > 66000
                            THEN left(response, 33000) || E'\\n...\\n' || right(response, 33000)
                            ELSE response END
                FROM turns WHERE thread_id = %s AND id > %s
                ORDER BY id
                """,
                (thread_id, context.through),
            )
            async for turn_id, agent, prompt, response in cursor:
                context.add(turn_id, agent, prompt, response)
    return context

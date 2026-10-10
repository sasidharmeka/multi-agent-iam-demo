"""Small bounded in-memory context store for natural follow-up questions."""

from __future__ import annotations

import asyncio
import re
from collections import OrderedDict

from iam_agent.models import ConversationTurn


def select_context(
    turns: list[ConversationTurn], query: str, max_turns: int,
) -> list[ConversationTurn]:
    """Keep recent dialogue plus a small set of older lexically relevant turns.

    Avoid sending entire conversation histories or unrelated users' data to LLMs.
    """
    if len(turns) <= max_turns or not query.strip():
        return turns[-max_turns:]
    recent_count = max(1, max_turns - min(2, max_turns // 3))
    recent = turns[-recent_count:]
    older = turns[:-recent_count]
    keywords = set(re.findall(r"[a-z0-9_]{3,}", query.casefold()))
    stopwords = {"the", "and", "what", "this", "that", "with", "from", "about"}
    keywords.difference_update(stopwords)

    def relevance(turn: ConversationTurn) -> int:
        searchable = " ".join([
            turn.user_message,
            *turn.entities, *turn.topics, *turn.intents,
            *(domain.value for domain in turn.domains),
        ]).casefold()
        tokens = set(re.findall(r"[a-z0-9_]{3,}", searchable))
        return len(keywords & tokens)

    scored = sorted(
        enumerate(older), key=lambda pair: (relevance(pair[1]), pair[0]), reverse=True,
    )
    if not scored or relevance(scored[0][1]) == 0:
        return turns[-max_turns:]
    selected = scored[:max_turns - recent_count]
    relevant = [older[index] for index in sorted(index for index, _ in selected)]
    return relevant + recent


class ConversationStore:
    def __init__(self, *, max_sessions: int, max_turns: int):
        self.max_sessions = max_sessions
        self.max_turns = max_turns
        self._sessions: OrderedDict[str, list[ConversationTurn]] = OrderedDict()
        self._lock = asyncio.Lock()

    async def get(self, key: str, query: str = "") -> list[ConversationTurn]:
        async with self._lock:
            turns = self._sessions.get(key, [])
            if key in self._sessions:
                self._sessions.move_to_end(key)
            return select_context(list(turns), query, self.max_turns)

    async def append(self, key: str, turn: ConversationTurn) -> None:
        async with self._lock:
            turns = self._sessions.setdefault(key, [])
            turns.append(turn)
            self._sessions[key] = turns[-self.max_turns :]
            self._sessions.move_to_end(key)
            while len(self._sessions) > self.max_sessions:
                self._sessions.popitem(last=False)

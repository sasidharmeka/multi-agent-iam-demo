"""Firestore-backed conversation history, scoped to a verified principal.

This is opt-in. Never fall back silently to process memory when enabled.
"""
from __future__ import annotations

import asyncio
import hashlib
from datetime import datetime

from google.cloud import firestore

from iam_agent.conversation import select_context
from iam_agent.models import ConversationTurn


def _key_parts(key: str) -> tuple[str, str]:
    # chat._conversation_key uses space:thread:principal. Web principals are
    # verified before the key is assembled; don't trust an unverified key.
    parts = key.rsplit(":", 1)
    if len(parts) != 2 or not parts[1]:
        raise ValueError("Conversation key must include an authenticated principal")
    return parts[1].casefold(), parts[0]


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class FirestoreConversationStore:
    def __init__(self, *, max_sessions: int, max_turns: int, project: str | None = None):
        self.max_sessions = max_sessions
        self.max_turns = max_turns
        self.client = firestore.Client(project=project)

    def _refs(self, key: str):
        principal, conversation = _key_parts(key)
        owner_ref = self.client.collection("iam_conversation_owners").document(_digest(principal))
        conv_ref = owner_ref.collection("conversations").document(_digest(conversation))
        return principal, conversation, conv_ref

    async def get(self, key: str, query: str = "") -> list[ConversationTurn]:
        return await asyncio.to_thread(self._get_sync, key, query)

    def _get_sync(self, key: str, query: str = "") -> list[ConversationTurn]:
        principal, _, ref = self._refs(key)
        snapshot = ref.get()
        if not snapshot.exists:
            return []
        data = snapshot.to_dict() or {}
        if data.get("principal") != principal:
            raise PermissionError("Conversation owner mismatch")
        docs = (
            ref.collection("turns")
            .order_by("created_at", direction=firestore.Query.DESCENDING)
            .limit(min(max(self.max_turns * 10, 40), 150))
            .stream()
        )
        turns = [ConversationTurn.model_validate(d.to_dict()["turn"]) for d in docs]
        return select_context(list(reversed(turns)), query, self.max_turns)

    async def append(self, key: str, turn: ConversationTurn) -> None:
        await asyncio.to_thread(self._append_sync, key, turn)

    def _append_sync(self, key: str, turn: ConversationTurn) -> None:
        principal, conversation, ref = self._refs(key)
        # A new auto-ID ensures concurrent writes cannot overwrite each other.
        batch = self.client.batch()
        batch.set(
            ref,
            {
                "principal": principal,
                "conversation_key": conversation,
                "updated_at": firestore.SERVER_TIMESTAMP,
                "title": turn.user_message[:100],
            },
            merge=True,
        )
        doc = ref.collection("turns").document()
        batch.set(
            doc,
            {
                "created_at": firestore.SERVER_TIMESTAMP,
                "turn": turn.model_dump(mode="json"),
                "domains": [str(d) for d in turn.domains],
                "entities": turn.entities[:30],
                "topics": turn.topics[:30],
                "intents": turn.intents[:8],
            },
        )
        batch.commit()

    async def list_conversations(self, principal: str, *, limit: int = 50) -> list[dict]:
        return await asyncio.to_thread(self._list_sync, principal.casefold(), limit)

    def _list_sync(self, principal: str, limit: int) -> list[dict]:
        owner = self.client.collection("iam_conversation_owners").document(_digest(principal))
        result = []
        docs = (
            owner.collection("conversations")
            .order_by("updated_at", direction=firestore.Query.DESCENDING)
            .limit(min(limit, 100))
            .stream()
        )
        for doc in docs:
            data = doc.to_dict() or {}
            if data.get("principal") != principal:
                continue
            updated_at = data.get("updated_at")
            result.append(
                {
                    "conversation_key": data.get("conversation_key", ""),
                    "title": data.get("title", "Conversation"),
                    "updated_at": (
                        updated_at.isoformat() if isinstance(updated_at, datetime) else None
                    ),
                }
            )
        return result

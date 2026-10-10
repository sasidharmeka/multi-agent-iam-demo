"""Conversation memory selection remains bounded and respects context."""

from iam_agent.conversation import select_context
from iam_agent.models import ConversationTurn, IAMDomain


def test_relevant_older_turn_survives_bounded_memory():
    turns = [
        ConversationTurn(
            user_message="Explain cross source privilege drift",
            assistant_summary="Privilege drift was observed.",
            topics=["privilege_drift"],
            domains=[IAMDomain.ACCESS_AND_PROVISIONING],
        ),
        *[
            ConversationTurn(
                user_message=f"Show login events for day {index}",
                assistant_summary=f"Result {index}",
            )
            for index in range(7)
        ],
    ]
    selected = select_context(turns, "Tell me more about privilege drift", 6)
    assert len(selected) == 6
    assert selected[0].topics == ["privilege_drift"]
    assert selected[-1].user_message == "Show login events for day 6"


def test_unrelated_older_context_is_not_retained():
    turns = [
        ConversationTurn(user_message=f"Unrelated event {index}", assistant_summary="OK")
        for index in range(10)
    ]
    selected = select_context(turns, "What about MFA bypass?", 6)
    assert len(selected) <= 6
    assert selected[-1].user_message == "Unrelated event 9"
    assert selected[0].user_message != "Unrelated event 0"

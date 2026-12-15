"""The tutor proposal: one JSON object, a reply that is not blank, one question id at most."""

from uuid import UUID

import pytest

from synapse.agents.core import tutor
from synapse.agents.core.tutor import MAX_REPLY_CHARS, TutorProposal

QUESTION = "0190f0a0-0000-7000-8000-000000000001"


def test_a_reply_without_a_question_parses_with_no_question_id() -> None:
    proposal = tutor.parse('{"reply": "A limit is a value approached.", "question_id": null}')
    assert proposal == TutorProposal(reply="A limit is a value approached.", question_id=None)


def test_a_question_id_must_be_a_uuid() -> None:
    proposal = tutor.parse(f'{{"reply": "Try this.", "question_id": "{QUESTION}"}}')
    assert proposal is not None
    assert proposal.question_id == UUID(QUESTION)
    assert tutor.parse('{"reply": "Try this.", "question_id": "not-a-uuid"}') is None


def test_the_question_id_may_be_left_out() -> None:
    proposal = tutor.parse('{"reply": "Just the explanation."}')
    assert proposal is not None
    assert proposal.question_id is None


@pytest.mark.parametrize(
    "answer",
    [
        "Just some prose.",
        "",
        '{"reply": "   ", "question_id": null}',
        '{"reply": "Hi", "question_id": null, "state": "learned"}',
        '["reply"]',
        '{"question_id": null}',
        '{"reply": "' + "x" * (MAX_REPLY_CHARS + 1) + '", "question_id": null}',
    ],
)
def test_anything_else_is_not_a_proposal(answer: str) -> None:
    assert tutor.parse(answer) is None


def test_the_stored_reply_is_the_reply_without_outer_whitespace() -> None:
    proposal = tutor.parse('{"reply": "\\n  A derivative is a rate.  \\n", "question_id": null}')
    assert proposal is not None
    assert tutor.reply_text(proposal) == "A derivative is a rate."


def test_every_refusal_has_a_fixed_text_with_no_user_text() -> None:
    assert set(tutor.REFUSAL_TEXT) == {"concept", "schema", "question", "busy"}
    for text in tutor.REFUSAL_TEXT.values():
        assert text.endswith(".")
        assert "{" not in text

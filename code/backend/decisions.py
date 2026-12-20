import re
import unicodedata

from ....infrastructure.db.repositories import interactions, runs


def _norm_question(text: object) -> str:
    if not isinstance(text, str):
        return ""
    cleaned = re.sub(r"[\s\u3000]+", "", unicodedata.normalize("NFKC", text).casefold())
    return re.sub(r"[.,;:?!'\"`~()\[\]{}<>\-_/\\。，；：？！、（）【】《》“”‘’]+", "", cleaned)


def _question_similar(form_q: object, card_q: str) -> bool:
    left, right = _norm_question(form_q), _norm_question(card_q)
    if not left or not right:
        return False
    if left == right:
        return True
    if min(len(left), len(right)) >= 6 and (left in right or right in left):
        return True
    if min(len(left), len(right)) < 4:
        return False
    left_bi = {left[i:i + 2] for i in range(len(left) - 1)}
    right_bi = {right[i:i + 2] for i in range(len(right) - 1)}
    if not left_bi or not right_bi:
        return False
    dice = (2 * len(left_bi & right_bi)) / (len(left_bi) + len(right_bi))
    return dice >= 0.72


def _matches_card_scope(form: dict, card, interaction_id: str) -> bool:
    scope = form.get("scope") if isinstance(form.get("scope"), dict) else {}
    subject_id = scope.get("subjectId") or scope.get("cardId")
    scoped_iid = scope.get("interactionId") or form.get("interactionId")
    if scoped_iid is not None and str(scoped_iid).strip() != interaction_id:
        return False
    if subject_id is not None:
        return str(subject_id).strip() == card.id
    return _question_similar(form.get("question"), card.question)


def reply(db, run, view, op):
    """The model names the card and the answered question. What the person said, and who said it, come from the answer."""
    card = view.decisions.cards.get(str(op.get("card_id", "")).strip())
    interaction_id = str(op.get("interaction_id", "")).strip()
    found = interactions.get(db, interaction_id) if db is not None and card and interaction_id else None
    asker = runs.get(db, found["runId"]) if found else None
    answered = interactions.answered_at(db, interaction_id) if found else None
    form, answer = (found or {}).get("form") or {}, (found or {}).get("answer") or {}
    # The person saw this card's question with every one of its options, including the fixed ones.
    shown = sorted(str(o.get("id") or "").strip() for o in form.get("options") or [] if isinstance(o, dict))
    if not (found and asker and answered and found["type"] == "decision_request" and found["status"] == "answered"
            and found["answerSource"] == "user" and found["answeredBy"] and asker.get("projectId") == view.matter_id
            and _matches_card_scope(form, card, interaction_id)
            and shown == sorted(o.key for o in card.options)):
        raise ValueError("LIT_REPLY_NOT_ANSWERED")
    choice = answer.get("choice")
    return {"op": "record_reply", "card_id": card.id, "interaction_id": interaction_id,
            "raw_text": answer["text"] if isinstance(answer.get("text"), str) else "",
            "choice": None if choice == "other" else choice, "by_user": found["answeredBy"],
            # When they answered decides whether they held the authority and which of their answers is newest.
            "at": answered.isoformat()}


ENRICHERS = {"decisions.reply": reply}

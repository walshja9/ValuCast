"""Verified scoring-method transitions shared by the Buys review and daily publish gates."""
from datetime import date, datetime

BUY_HISTORY_BLOCKER = "ValuCast Buy momentum is launch-limited until review approves neutral-momentum launch or more dated history accumulates."
BUY_REVIEW_BLOCKER = "ValuCast Buy review has not approved changing the public /buys source."
REVIEW_HISTORY_BLOCKER = "ValuCast Buy momentum is history-limited until review approves neutral-momentum launch or more dated ValuCast score archives accumulate."


def publication_day(value):
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        return None


def valid_rank_archive(payload, day):
    """Only a dated board with identifiable players can attest to the previous method."""
    if not isinstance(payload, dict):
        return False
    dates = {publication_day(payload[k]) for k in ("date", "generated_at") if k in payload}
    if dates != {day} or not all(isinstance(payload.get(k, {}), dict) for k in ("rank_contract", "validation")):
        return False
    board = payload.get("board")
    if not isinstance(board, list) or not board:
        return False
    # Older archives may predate ranked_count. Never ignore a declared size.
    count = payload.get("ranked_count", len(board))
    if type(count) is not int or count != len(board):
        return False
    seen = set()
    for row in board:
        if not isinstance(row, dict) or row.get("role") not in ("hitter", "pitcher"):
            return False
        pid = row.get("mlbam_id")
        if type(pid) not in (int, str) or not str(pid).strip():
            return False
        key = (str(pid).strip(), row["role"])
        if key in seen:
            return False
        seen.add(key)
    return True


def valid_score_transition(receipt, generated_at):
    if not isinstance(receipt, dict) or not generated_at:
        return False
    try:
        today = date.fromisoformat(receipt["date"])
        previous_day = date.fromisoformat(receipt["previous_date"])
    except (KeyError, TypeError, ValueError):
        return False
    if previous_day >= today or today.isoformat() != publication_day(generated_at):
        return False
    old, new = receipt.get("previous"), receipt.get("current")
    for signature in (old, new):
        if not isinstance(signature, dict):
            return False
        version = signature.get("rank_version")
        if not isinstance(version, str) or not version.strip():
            return False
        fields = set(signature) - {"rank_version"}
        if len(fields) > 1 or fields - {"scout_list_method", "prospect_score_method"}:
            return False
        if any(not isinstance(signature[f], str) or not signature[f].strip() for f in fields):
            return False
    # Old publications may predate method IDs. A bare version bump is not a verified change.
    old_method = {k: v for k, v in old.items() if k != "rank_version"}
    new_method = {k: v for k, v in new.items() if k != "rank_version"}
    return bool(new_method) and new_method != old_method


def verified_score_hold(validation, generated_at):
    receipt = validation.get("verified_score_method_hold")
    return (valid_score_transition(receipt, generated_at)
            and receipt == validation.get("score_method_transition")
            and validation.get("blockers") == [BUY_REVIEW_BLOCKER, BUY_HISTORY_BLOCKER])

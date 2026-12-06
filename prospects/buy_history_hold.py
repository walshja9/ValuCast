"""Verified scoring-method transitions shared by the Buys review and daily publish gates."""
from datetime import date

BUY_HISTORY_BLOCKER = "ValuCast Buy momentum is launch-limited until review approves neutral-momentum launch or more dated history accumulates."
BUY_REVIEW_BLOCKER = "ValuCast Buy review has not approved changing the public /buys source."
REVIEW_HISTORY_BLOCKER = "ValuCast Buy momentum is history-limited until review approves neutral-momentum launch or more dated ValuCast score archives accumulate."


def valid_score_transition(receipt, generated_at):
    if not isinstance(receipt, dict) or not generated_at:
        return False
    try:
        today = date.fromisoformat(receipt["date"])
        previous_day = date.fromisoformat(receipt["previous_date"])
    except (KeyError, TypeError, ValueError):
        return False
    if previous_day >= today or today.isoformat() != str(generated_at)[:10]:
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

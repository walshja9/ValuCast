"""Display-only public consensus. Each median must carry its own coverage."""

import re


def public_field_comparison(row):
    """Return safe display fields, without altering a dated claim or its outcome."""
    count = row.get("board_count")
    rank = row.get("consensus_rank")
    label = row.get("field_label")
    # Older no-claim rows store the median only in the canonical label. Its
    # count must agree with the independent numeric field before it can render.
    old_median = re.fullmatch(r"(\d+) boards, consensus ~#(\d+)", label) if isinstance(label, str) else None
    if rank is None and old_median and type(count) is int and int(old_median[1]) == count:
        rank = int(old_median[2])
    qualified = type(count) is int and count >= 2 and type(rank) is int and rank > 0
    if old_median and (int(old_median[1]) != count or int(old_median[2]) != rank):
        qualified = False
    if isinstance(label, str) and (label.startswith("1 board,") or label == "no public board inside 600"):
        qualified = False
    if qualified:
        text = f"Field median ~#{rank} across {count} boards"
    elif type(count) is int and count == 1:
        text = "One qualifying outside board"
    elif type(count) is int and count == 0:
        text = "No qualifying outside boards"
    else:
        text = "Field median unavailable"
    own = row.get("valucast_rank")
    gap = row.get("divergence")
    return {
        "field_label": text,
        "consensus_rank": rank if qualified else None,
        "divergence": gap if qualified and type(own) is int and type(gap) is int and gap == rank - own else None,
        "near_note": None,
    }


def public_comparison_rows(rows):
    return [dict(row, **public_field_comparison(row)) for row in rows or [] if isinstance(row, dict)]

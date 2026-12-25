"""Display-only groupings of published Scout grades. Never change the order."""
from decimal import Decimal


GAP_POINTS = 10
GRADE_RANGES = (
    (80, "80–100"), (60, "60–79.99"), (40, "40–59.99"),
    (20, "20–39.99"), (10, "10–19.99"), (5, "5–9.99"), (0, "under 5"),
)


def displayed_grade(grade):
    # Compare the same hundredths readers see on the board and in the graphic.
    return Decimal(f"{grade:.2f}")


def board_dividers(rows, filters, positions, preceding=None):
    """Restart ranges on each page. A name search can hide intervening players."""
    if filters["rank_by"] == "fantasy":
        return {}
    compare = filters.get("org") and not filters["search"]
    result = {}
    previous, last_range, last_position = None, None, None
    if compare and preceding and preceding["clean_rank"] is not None and preceding.get("grade") is not None:
        previous = displayed_grade(preceding["grade"])
        last_position = positions.get(preceding["mlbam_id"])
    for row in rows:
        pid = row["mlbam_id"]
        if row["clean_rank"] is None or row.get("grade") is None:
            if previous is not None or (last_range is None and preceding is not None):
                result[pid] = ("Ungraded", "")
            previous, last_range, last_position = None, "Ungraded", None
            continue
        grade = displayed_grade(row["grade"])
        if not grade.is_finite() or not 0 <= grade <= 100:
            previous, last_range, last_position = None, None, None
            continue
        band = next(label for floor, label in GRADE_RANGES if grade >= floor)
        position = positions.get(pid)
        gap = None
        if (compare and previous is not None and previous.is_finite() and previous >= grade
                and last_position is not None and position == last_position + 1):
            gap = previous - grade
        if band != last_range or (gap is not None and gap >= GAP_POINTS):
            heading = f"Grade {band}" if band != last_range else "Grade gap"
            detail = f"#{last_position} to #{position} · {gap:.2f} pts" if gap is not None else ""
            result[pid] = (heading, detail)
        previous, last_range, last_position = grade, band, position
    return result

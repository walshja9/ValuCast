from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

import app as site


@pytest.mark.parametrize("label,rank,overall,bonus", [
    ("5×5", 9, 131, 10_350_000), ("Points", 8, 119, None), ("Custom", None, None, None),
])
def test_draft_share_graphic_uses_both_selected_ranks(monkeypatch, label, rank, overall, bonus):
    row = SimpleNamespace(name="Test Hitter")
    stats = "46 PA at High-A · .167/.326/.333" if bonus else "No pro stats on record yet."
    info = dict(rank=rank, overall=overall, format_label=label, headline="2026 draft, pick 1 · Chicago White Sox",
                stats=stats, bonus=bonus)
    drawn = []
    original_text = ImageDraw.ImageDraw.text

    def record(draw, xy, text, *args, **kwargs):
        drawn.append(text)
        return original_text(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record)
    with Image.open(BytesIO(site._draft_estimate_png(row, info))) as image:
        image.load()
    assert all(value in drawn for value in (row.name, info["headline"], stats, "Based on draft position"))
    assert f"{label} dynasty prospects" in drawn and "Overall dynasty" in drawn
    assert [text for text in drawn if text.startswith("#")] == (
        [f"#{rank}", f"#{overall}"] if rank is not None else []
    )
    assert ("Signing bonus" in drawn) == (bonus is not None)
    if rank is None:
        assert "Unavailable" in drawn

from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]


def test_roto_selector_names_the_player_pool_scale():
    page = (ROOT / "templates/index.html").read_text(encoding="utf-8")
    label = re.search(r'<input[^>]*name="mode" value="roto"[^>]*>\s*<span>([^<]+)</span>', page)
    assert label and label.group(1) == "Roto (player-pool gaps)"

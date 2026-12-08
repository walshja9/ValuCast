import csv
import io
from types import SimpleNamespace

from web.scout_rehearsal_views import create_app


def test_combined_download_uses_requested_format_and_active_role_price():
    def side(value, order):
        return {"value": value, "prospect_rank": order, "dynasty_rank": order}
    def row(key, role, kind, standard, points):
        return dict(id=key, mlbam_id=10, name="Invented player", player_type=kind, role=role, prices={
            "5x5": {"current": None, "repriced": standard}, "points": {"current": None, "repriced": points}})
    pitcher = row("a", "pitcher", "prospect", side(7.125, 2), side(19.875, 1))
    hitter = row("b", "hitter", "mlb", side(8.1288, 1), side(12.1256, 2))
    hitter["prices"]["5x5"]["repriced"]["prospect_rank"] = None
    hitter["prices"]["points"]["repriced"]["prospect_rank"] = None
    edition = SimpleNamespace(prices={"dynasty": [hitter, pitcher], "formats": ["5x5", "points"],
                                       "snapshot_generated_at": "2026-12-07T00:00:00Z"})
    client = create_app(SimpleNamespace(get=lambda: edition)).test_client()
    def fetch(fmt):
        response = client.get("/export?mode=dd_dynasty&preset=" + fmt)
        assert response.status_code == 200
        return list(csv.DictReader(io.StringIO(response.get_data(as_text=True))))
    pts = fetch("points")
    assert [(r["ID"], r["Role"], r["Prospect Rank"], r["Dynasty Value"], r["Valuation format"]) for r in pts] == [
        ("a", "pitcher", "1", "19.875", "points"), ("b", "hitter", "", "12.1256", "points")]
    assert [r["ID"] for r in fetch("5x5")] == ["b", "a"]
    assert client.get("/export?mode=dd_dynasty&preset=unknown").status_code == 400

import hashlib
import io
import json
import math
from pathlib import Path

from PIL import Image

from app import app


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "static" / "app.webmanifest"


def test_install_manifest_contract_and_icons():
    payload = json.loads(MANIFEST.read_text(encoding="utf-8"))

    assert payload == {
        "id": "/",
        "name": "ValuCast",
        "short_name": "ValuCast",
        "description": "Fantasy baseball values, prospect intelligence, and league-aware decisions.",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "background_color": "#1a2426",
        "theme_color": "#1a2426",
        "icons": [
            {
                "src": "/static/brand/app-icons/icon-192.png",
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "any",
            },
            {
                "src": "/static/brand/app-icons/icon-512.png",
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any",
            },
            {
                "src": "/static/brand/app-icons/icon-maskable-512.png",
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "maskable",
            },
        ],
    }

    for icon in payload["icons"]:
        path = ROOT / icon["src"].lstrip("/")
        assert path.exists()
        expected = tuple(int(part) for part in icon["sizes"].split("x"))
        with Image.open(path) as image:
            assert image.size == expected

    response = app.test_client().get("/static/app.webmanifest")
    assert response.status_code == 200
    assert response.mimetype == "application/manifest+json"


def test_served_icons_match_approved_a1_bundle():
    receipt = json.loads((ROOT / "tests/fixtures/app-icons-a1.json").read_text())["variants"]["A1"]
    client = app.test_client()
    for name, spec in receipt.items():
        directory = "/static/" if name in {"favicon.ico", "favicon.svg", "apple-touch-icon.png"} else "/static/brand/app-icons/"
        response = client.get(directory + name)
        assert response.status_code == 200, name
        assert hashlib.sha256(response.data).hexdigest() == spec["sha256"], name
        if "size" in spec:
            with Image.open(io.BytesIO(response.data)) as image:
                size = spec["size"]
                assert image.size == (size, size) and image.mode == spec["mode"], name
                if "safe_radius_px" in spec:
                    green = (30, 107, 74)
                    pixels = image.load()
                    radius = max(math.hypot(x + .5 - size / 2, y + .5 - size / 2)
                                 for y in range(size) for x in range(size) if pixels[x, y] != green)
                    assert round(radius, 3) == spec["foreground_max_radius_px"]
                    assert radius <= spec["safe_radius_px"] == size * .4
    ico = client.get("/favicon.ico")
    assert ico.status_code == 200 and ico.data == client.get("/static/favicon.ico").data
    with Image.open(io.BytesIO(ico.data)) as image:
        assert image.ico.sizes() == {(n, n) for n in receipt["favicon.ico"]["sizes"]}
        for size in receipt["favicon.ico"]["sizes"]:
            with Image.open(ROOT / f"static/brand/app-icons/favicon-{size}.png") as frame:
                assert image.ico.getimage((size, size)).convert("RGBA").tobytes() == frame.tobytes()


def test_every_full_page_links_the_install_manifest():
    client = app.test_client()
    for path in ("/", "/dynasty", "/prospects", "/redraft", "/methodology"):
        response = client.get(path)
        assert response.status_code == 200
        assert b'rel="manifest"' in response.data
        assert b'href="/static/app.webmanifest"' in response.data
        assert b'rel="icon" href="/static/favicon.ico"' in response.data
        assert b'rel="icon" href="/static/favicon.svg" type="image/svg+xml" sizes="any"' in response.data
        assert b'rel="apple-touch-icon" href="/static/apple-touch-icon.png" sizes="180x180"' in response.data


def test_share_preview_honors_the_same_theme_before_first_paint():
    from bs4 import BeautifulSoup

    client = app.test_client()
    board = BeautifulSoup(client.get("/redraft").data, "html.parser").head
    preview = client.get("/redraft/share-card?limit=50")
    assert preview.status_code == 200
    head = BeautifulSoup(preview.data, "html.parser").head
    meta = head.select_one('meta[name="theme-color"]')
    assert meta and meta["data-day"] == "#f4f2eb" and meta["data-night"] == "#1a2426"
    assert meta == board.select_one('meta[name="theme-color"]')
    initializer = head.find("script")
    assert initializer and initializer.get_text() == board.find("script").get_text()
    assert initializer.find_previous("link", rel="stylesheet") is None
    assert meta in list(initializer.previous_siblings)


def test_install_control_is_accessible_and_hidden_by_default():
    html = app.test_client().get("/").data

    assert b'id="install-app-button"' in html
    assert b'type="button"' in html
    assert b'class="footer-install" hidden' in html
    assert b"Install ValuCast" in html
    assert b'id="install-app-dialog"' in html
    assert b'aria-labelledby="install-app-title"' in html
    assert b"Share" in html
    assert b"Add to Home Screen" in html
    # Embedded-browser guidance (review P2): X's in-app browser has no Add to
    # Home Screen — the dialog must route those users to a real browser first.
    assert b"inside X or another app" in html
    assert b"Safari or Chrome" in html
    assert b'src="/static/install-app.js"' in html


def test_install_controller_has_all_fail_closed_paths():
    script = (ROOT / "static" / "install-app.js").read_text(encoding="utf-8")

    for marker in (
        "beforeinstallprompt",
        "appinstalled",
        "(display-mode: standalone)",
        "navigator.standalone",
        "maxTouchPoints",
        "showModal",
    ):
        assert marker in script
    assert "serviceWorker" not in script
    assert "caches." not in script


def test_install_styles_preserve_tap_target_and_native_dialog():
    css = app.test_client().get("/static/style.css").data

    assert b".footer-install" in css
    assert b"min-height: 44px" in css
    assert b".install-app-dialog::backdrop" in css

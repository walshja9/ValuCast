"""Shared HTML wrappers for static share-card PNG routes."""

from __future__ import annotations

from html import escape
from pathlib import Path


# Keep the builder independent of a Flask request while sharing the site's
# inline theme initializer, so a saved preference applies on first paint.
_THEME_HEAD = (Path(__file__).resolve().parents[1] / "templates/partials/_theme_head.html").read_text(encoding="utf-8")


def build_share_preview_html(
    *,
    title: str,
    subtitle: str,
    png_url: str,
    filename: str,
    public_png_url: str,
    public_page_url: str,
    description: str,
    image_alt: str,
    back_url: str,
    back_label: str,
    preliminary: bool = False,
) -> str:
    """Return the small branded preview/download shell for a share PNG."""
    safe_title = escape(title)
    safe_subtitle = escape(subtitle)
    safe_png_url = escape(png_url)
    safe_public_png_url = escape(public_png_url)
    safe_public_page_url = escape(public_page_url)
    safe_description = escape(description)
    safe_filename = escape(filename)
    safe_alt = escape(image_alt)
    safe_back_url = escape(back_url)
    safe_back_label = escape(back_label)
    heading = safe_title
    notice = ""
    if preliminary:
        heading += ' <span class="preliminary-tag">Preliminary</span>'
        notice = ('<p class="notice" role="status">Prospect values are preliminary. '
                  "They haven't passed ValuCast's publication check.</p>")
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  {_THEME_HEAD}
  <title>{safe_title} | ValuCast</title>
  <meta name="description" content="{safe_description}">
  <meta property="og:type" content="website">
  <meta property="og:site_name" content="ValuCast">
  <meta property="og:title" content="{safe_title} | ValuCast">
  <meta property="og:description" content="{safe_description}">
  <meta property="og:url" content="{safe_public_page_url}">
  <meta property="og:image" content="{safe_public_png_url}">
  <meta property="og:image:width" content="1080">
  <meta name="twitter:card" content="summary_large_image">
  <meta name="twitter:title" content="{safe_title} | ValuCast">
  <meta name="twitter:description" content="{safe_description}">
  <meta name="twitter:image" content="{safe_public_png_url}">
  <link rel="stylesheet" href="/static/style.css">
  <link rel="stylesheet" href="/static/site-theme.css">
  <style>
    body {{ margin: 0; background: var(--bg); color: var(--ink); font-family: var(--font-body); }}
    main {{ min-height: 100vh; display: grid; place-items: center; gap: 16px; padding: 24px; }}
    .meta, .actions, .card-wrap {{ width: min(1080px, 100%); }}
    h1 {{ margin: 0 0 4px; color: var(--ink); font: 600 22px/1.2 var(--font-display); }}
    p {{ margin: 0; color: var(--muted); font-weight: 500; }}
    img {{ width: 100%; height: auto; display: block; border-radius: 16px; box-shadow: var(--shadow-soft); }}
    .actions {{ display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 12px; align-items: center; }}
    .actions a {{ display: inline-flex; align-items: center; min-height: 44px; }}
    .download {{ color: var(--accent-ink); background: var(--accent); border-radius: 8px; padding: 10px 16px; text-decoration: none; font-weight: 700; }}
    .back {{ color: var(--muted); text-decoration: none; font-weight: 600; }}
  </style>
</head>
<body>
  <main>
    <div class="meta">
      <h1>{heading}</h1>{notice}
      <p>{safe_subtitle}</p>
    </div>
    <div class="card-wrap"><img src="{safe_png_url}" alt="{safe_alt}"></div>
    <div class="actions">
      <a class="back" href="{safe_back_url}">{safe_back_label}</a>
      <a class="download" href="{safe_png_url}" download="{safe_filename}">Download PNG</a>
    </div>
  </main>
</body>
</html>"""

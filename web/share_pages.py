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
    page_title: str | None = None,
) -> str:
    """Return the small branded preview/download shell for a share PNG."""
    safe_title = escape(title)
    safe_page_title = escape(page_title) if page_title is not None else f"{safe_title} | ValuCast"
    safe_subtitle = escape(subtitle)
    safe_png_url = escape(png_url)
    safe_public_png_url = escape(public_png_url)
    safe_public_page_url = escape(public_page_url)
    safe_description = escape(description)
    safe_filename = escape(filename)
    safe_alt = escape(image_alt)
    safe_back_url = escape(back_url)
    safe_back_label = escape(back_label)
    badge = ""
    notice = ""
    if preliminary:
        badge = ' <span class="preliminary-tag">Preliminary</span>'
        notice = ('<p class="notice" role="status">Prospect values are preliminary. '
                  "They haven't passed ValuCast's publication check.</p>")
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  {_THEME_HEAD}
  <title>{safe_page_title}</title>
  <meta name="description" content="{safe_description}">
  <meta property="og:type" content="website">
  <meta property="og:site_name" content="ValuCast">
  <meta property="og:title" content="{safe_page_title}">
  <meta property="og:description" content="{safe_description}">
  <meta property="og:url" content="{safe_public_page_url}">
  <meta property="og:image" content="{safe_public_png_url}">
  <meta property="og:image:width" content="1080">
  <meta name="twitter:card" content="summary_large_image">
  <meta name="twitter:title" content="{safe_page_title}">
  <meta name="twitter:description" content="{safe_description}">
  <meta name="twitter:image" content="{safe_public_png_url}">
  <link rel="stylesheet" href="/static/style.css">
  <link rel="stylesheet" href="/static/site-theme.css">
  <style>
    body {{ margin: 0; background: var(--bg); color: var(--ink); font-family: var(--font-body); }}
    main {{ min-height: 100vh; display: grid; align-content: start; justify-items: center; gap: 16px; padding: 24px; }}
    .meta, .actions, .card-wrap {{ width: min(1080px, 100%); }}
    h1 {{ display: inline; margin: 0; color: var(--ink); font: 600 22px/1.2 var(--font-display); }}
    p {{ margin: 0; color: var(--muted); font-weight: 500; }}
    .caption {{ margin-top: 4px; }}
    img {{ width: 100%; height: auto; display: block; border-radius: 16px; box-shadow: var(--shadow-soft); }}
    .actions {{ display: flex; flex-wrap: wrap; justify-content: flex-start; gap: 12px; align-items: center; }}
    .actions a {{ display: inline-flex; align-items: center; height: 44px; }}
    .download {{ color: var(--accent-ink); background: var(--accent); border-radius: 4px; padding: 0 16px; text-decoration: none; font-weight: 700; }}
    .back {{ color: var(--muted); text-decoration: none; font-weight: 600; }}
  </style>
</head>
<body>
  <main>
    <div class="meta">
      <h1>{safe_title}</h1>{badge}
      <p class="caption">{safe_subtitle}</p>{notice}
    </div>
    <div class="actions">
      <a class="download" href="{safe_png_url}" download="{safe_filename}">Download PNG</a>
      <a class="back" href="{safe_back_url}">{safe_back_label}</a>
    </div>
    <a class="card-wrap" href="{safe_png_url}"><img src="{safe_png_url}" alt="{safe_alt}"></a>
  </main>
</body>
</html>"""

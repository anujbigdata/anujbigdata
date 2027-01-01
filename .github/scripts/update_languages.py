#!/usr/bin/env python3
"""Aggregate language usage across public and private GitHub repositories
and render theme-aware light/dark SVG charts without exposing repository names.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from xml.sax.saxutils import escape

GRAPHQL_ENDPOINT = "https://api.github.com/graphql"
MAX_LANGUAGES = 7
SVG_WIDTH = 540
BAR_X = 20
BAR_Y = 40
BAR_WIDTH = 500
BAR_HEIGHT = 8

QUERY = """
query($cursor: String) {
  viewer {
    repositories(
      first: 100
      after: $cursor
      ownerAffiliations: OWNER
      isFork: false
    ) {
      pageInfo {
        hasNextPage
        endCursor
      }
      nodes {
        languages(first: 20, orderBy: {field: SIZE, direction: DESC}) {
          edges {
            size
            node {
              name
              color
            }
          }
        }
      }
    }
  }
}
"""

THEMES = {
    "light": {
        "border": "#D0D7DE",
        "text_primary": "#1F2328",
        "text_muted": "#59636E",
        "track": "#EFF2F5",
        "fallback_color": "#6E7781",
        "other_color": "#8C959F",
    },
    "dark": {
        "border": "#30363D",
        "text_primary": "#E6EDF3",
        "text_muted": "#8B949E",
        "track": "#21262D",
        "fallback_color": "#8B949E",
        "other_color": "#6E7681",
    },
}


def fetch_language_totals(token: str) -> list[tuple[str, int, str]]:
    """Query GitHub GraphQL API for aggregated language byte sizes across owned repos."""
    totals: dict[str, int] = {}
    colors: dict[str, str] = {}
    cursor: str | None = None

    while True:
        payload = json.dumps({"query": QUERY, "variables": {"cursor": cursor}}).encode("utf-8")
        req = urllib.request.Request(
            GRAPHQL_ENDPOINT,
            data=payload,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "User-Agent": "anujbigdata-profile-language-chart",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"GitHub API HTTP error: {exc.code} {exc.reason}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Network error contacting GitHub API: {exc.reason}") from exc

        if "errors" in body and body["errors"]:
            messages = "; ".join(err.get("message", "Unknown GraphQL error") for err in body["errors"])
            raise RuntimeError(f"GitHub GraphQL error: {messages}")

        repos = body["data"]["viewer"]["repositories"]
        for repo in repos.get("nodes") or []:
            if not repo:
                continue
            for edge in (repo.get("languages") or {}).get("edges") or []:
                size = int(edge.get("size") or 0)
                node = edge.get("node") or {}
                name = node.get("name")
                if not name or size <= 0:
                    continue
                totals[name] = totals.get(name, 0) + size
                if name not in colors and node.get("color"):
                    colors[name] = node["color"]

        page_info = repos["pageInfo"]
        if not page_info.get("hasNextPage"):
            break
        cursor = page_info.get("endCursor")

    ranked = sorted(totals.items(), key=lambda item: item[1], reverse=True)
    return [(name, size, colors.get(name, "")) for name, size in ranked]


def prepare_display_items(
    ranked: list[tuple[str, int, str]],
    fallback_color: str,
    other_color: str,
) -> list[tuple[str, float, str]]:
    """Convert raw byte totals into top languages plus an optional Other bucket."""
    total_bytes = sum(size for _, size, _ in ranked)
    if total_bytes <= 0:
        return []

    top = ranked[:MAX_LANGUAGES]
    remainder = sum(size for _, size, _ in ranked[MAX_LANGUAGES:])

    items: list[tuple[str, float, str]] = []
    for name, size, color in top:
        pct = (size / total_bytes) * 100.0
        if pct < 0.05:
            remainder += size
            continue
        items.append((name, pct, color or fallback_color))

    if remainder > 0:
        other_pct = (remainder / total_bytes) * 100.0
        if other_pct >= 0.05:
            items.append(("Other", other_pct, other_color))

    return items


def compute_bar_segments(items: list[tuple[str, float, str]]) -> list[tuple[float, float, str]]:
    """Compute exact x-offsets and widths summing to BAR_WIDTH."""
    if not items:
        return []

    total_pct = sum(pct for _, pct, _ in items)
    raw_widths = [max(2.0, (pct / total_pct) * BAR_WIDTH) for _, pct, _ in items]
    scale = BAR_WIDTH / sum(raw_widths)
    widths = [w * scale for w in raw_widths]

    segments: list[tuple[float, float, str]] = []
    cursor_x = float(BAR_X)
    for idx, (_, _, color) in enumerate(items):
        w = (BAR_X + BAR_WIDTH - cursor_x) if idx == len(items) - 1 else widths[idx]
        segments.append((cursor_x, w, color))
        cursor_x += w
    return segments


def render_svg(theme_name: str, ranked: list[tuple[str, int, str]], placeholder: bool = False) -> str:
    """Render a minimalist, GitHub-native SVG chart for the given theme."""
    theme = THEMES[theme_name]
    items = prepare_display_items(ranked, theme["fallback_color"], theme["other_color"])

    if placeholder:
        rows = 1
        height = 96
        body_svg = (
            f'  <rect x="{BAR_X}" y="{BAR_Y}" width="{BAR_WIDTH}" height="{BAR_HEIGHT}" '
            f'rx="4" fill="{theme["track"]}" />\n'
            f'  <text x="{BAR_X}" y="72" class="muted">Language stats sync automatically via GitHub Actions.</text>'
        )
    elif not items:
        height = 96
        body_svg = (
            f'  <rect x="{BAR_X}" y="{BAR_Y}" width="{BAR_WIDTH}" height="{BAR_HEIGHT}" '
            f'rx="4" fill="{theme["track"]}" />\n'
            f'  <text x="{BAR_X}" y="72" class="muted">No repository language data available yet.</text>'
        )
    else:
        rows = (len(items) + 1) // 2
        height = 72 + rows * 24 + 8
        segments = compute_bar_segments(items)

        bar_rects = "\n".join(
            f'    <rect x="{x:.2f}" y="{BAR_Y}" width="{w:.2f}" height="{BAR_HEIGHT}" fill="{escape(color)}" />'
            for x, w, color in segments
        )

        legend_entries: list[str] = []
        for idx, (name, pct, color) in enumerate(items):
            col = idx % 2
            row = idx // 2
            col_x = BAR_X if col == 0 else 284
            text_y = 74 + row * 24
            dot_cy = text_y - 4
            legend_entries.append(
                f'  <circle cx="{col_x + 5}" cy="{dot_cy}" r="4.5" fill="{escape(color)}" '
                f'stroke="{theme["border"]}" stroke-width="0.6" />\n'
                f'  <text x="{col_x + 16}" y="{text_y}" class="lang">{escape(name)}</text>\n'
                f'  <text x="{col_x + 236}" y="{text_y}" text-anchor="end" class="pct">{pct:.1f}%</text>'
            )

        body_svg = (
            f'  <defs>\n'
            f'    <clipPath id="bar-clip">\n'
            f'      <rect x="{BAR_X}" y="{BAR_Y}" width="{BAR_WIDTH}" height="{BAR_HEIGHT}" rx="4" />\n'
            f'    </clipPath>\n'
            f'  </defs>\n'
            f'  <rect x="{BAR_X}" y="{BAR_Y}" width="{BAR_WIDTH}" height="{BAR_HEIGHT}" rx="4" fill="{theme["track"]}" />\n'
            f'  <g clip-path="url(#bar-clip)">\n'
            f'{bar_rects}\n'
            f'  </g>\n'
            + "\n".join(legend_entries)
        )

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{SVG_WIDTH}" height="{height}" viewBox="0 0 {SVG_WIDTH} {height}" role="img" aria-label="Most used languages across public and private repositories">
  <style>
    .subtitle {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
      font-size: 12px;
      font-weight: 500;
      fill: {theme["text_muted"]};
    }}
    .lang {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
      font-size: 12.5px;
      font-weight: 500;
      fill: {theme["text_primary"]};
    }}
    .pct {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
      font-size: 12.5px;
      font-weight: 400;
      font-variant-numeric: tabular-nums;
      fill: {theme["text_muted"]};
    }}
    .muted {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
      font-size: 12px;
      fill: {theme["text_muted"]};
    }}
  </style>
  <rect x="0.5" y="0.5" width="{SVG_WIDTH - 1}" height="{height - 1}" rx="6" fill="none" stroke="{theme["border"]}" />
  <text x="{BAR_X}" y="25" class="subtitle">Aggregated across public &amp; private repositories</text>
{body_svg}
</svg>
"""


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate GitHub language breakdown SVGs.")
    parser.add_argument("--placeholder", action="store_true", help="Write initial placeholder SVGs.")
    parser.add_argument("--out-dir", default="assets", help="Output directory for SVG files.")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.placeholder:
        ranked: list[tuple[str, int, str]] = []
    else:
        token = os.environ.get("GH_METRICS_TOKEN", "").strip()
        if not token:
            print(
                "Error: GH_METRICS_TOKEN is not set. Add the LANG_STATS_TOKEN repository secret.",
                file=sys.stderr,
            )
            return 1
        ranked = fetch_language_totals(token)

    for theme_name in ("light", "dark"):
        svg = render_svg(theme_name, ranked, placeholder=args.placeholder)
        (out_dir / f"languages-{theme_name}.svg").write_text(svg, encoding="utf-8")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

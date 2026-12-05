#!/usr/bin/env python3
"""Generate light and dark SVG adoption charts from stable GitHub releases.

Includes only stable releases that were the latest release for at least 24 hours (which
excludes both brand-new releases <24h old and short-lived releases superseded within 24h),
while displaying total downloads across all stable releases in the header pill. When fewer
than ``MIN_CHART_POINTS`` releases pass that filter, every stable release is plotted instead,
so the chart is never a single dot.

Usage: python3 scripts/update_installs_chart.py
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
import html
import json
import math
import os
from pathlib import Path
from typing import Any
import urllib.request

DEFAULT_REPO = "Igloczek/better-xiaomi-cloud-map-extractor"
DEFAULT_ASSET = "better_xiaomi_cloud_map_extractor.zip"
DAY_SECONDS = 24 * 60 * 60
MIN_CHART_POINTS = 5
LIVE_SUBTITLE = "Stable releases live ≥ 24h · updated daily"
ALL_STABLE_SUBTITLE = "All stable releases · updated daily"

PALETTES: dict[str, dict[str, str]] = {
    "dark": {
        "bg": "#0d1117",
        "border": "#30363d",
        "title": "#f0f6fc",
        "subtitle": "#8b949e",
        "grid": "#21262d",
        "axis": "#8b949e",
        "line": "#41bdf5",
        "fill_top": "rgba(65, 189, 245, 0.34)",
        "fill_bot": "rgba(65, 189, 245, 0.02)",
        "dot_stroke": "#0d1117",
        "value": "#e6edf3",
        "pill_bg": "#161b22",
        "pill_border": "#30363d",
        "pill_text": "#58a6ff",
    },
    "light": {
        "bg": "#ffffff",
        "border": "#d0d7de",
        "title": "#1f2328",
        "subtitle": "#656d76",
        "grid": "#eaeef2",
        "axis": "#656d76",
        "line": "#0969da",
        "fill_top": "rgba(9, 105, 218, 0.22)",
        "fill_bot": "rgba(9, 105, 218, 0.01)",
        "dot_stroke": "#ffffff",
        "value": "#1f2328",
        "pill_bg": "#f6f8fa",
        "pill_border": "#d0d7de",
        "pill_text": "#0969da",
    },
}


def _escape_xml(value: Any) -> str:
    return html.escape(str(value), quote=True).replace("&#x27;", "&apos;")


def _parse_iso_timestamp(value: Any) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


def _release_downloads(release: Mapping[str, Any], asset_name: str | None) -> int:
    assets = release.get("assets")
    if not isinstance(assets, list):
        return 0
    total = 0
    for asset in assets:
        if not isinstance(asset, Mapping):
            continue
        if asset_name and asset.get("name") != asset_name:
            continue
        count = asset.get("download_count")
        if isinstance(count, (int, float)) and not isinstance(count, bool):
            total += int(count)
    return total


def select_chart_releases(
    releases: Sequence[Mapping[str, Any]],
    *,
    now: datetime | float | int | None = None,
    min_live_seconds: float = DAY_SECONDS,
    min_points: int = MIN_CHART_POINTS,
    asset_name: str | None = DEFAULT_ASSET,
) -> dict[str, Any]:
    """Select stable releases live as latest for at least ``min_live_seconds``.

    When fewer than ``min_points`` releases pass that filter, every stable release is
    returned instead (``live_filter_applied`` is then ``False``).

    Returns ``{"points": [...], "total_downloads": int, "live_filter_applied": bool}``, where
    ``total_downloads`` sums downloads across every stable release (excluding drafts and
    prereleases).
    """
    if now is None:
        now_ts = datetime.now(UTC).timestamp()
    elif isinstance(now, datetime):
        now_ts = (now if now.tzinfo is not None else now.replace(tzinfo=UTC)).timestamp()
    else:
        now_ts = float(now)

    stable: list[dict[str, Any]] = []
    for release in releases:
        if release.get("draft") or release.get("prerelease"):
            continue
        iso = release.get("published_at") or release.get("created_at")
        published_ts = _parse_iso_timestamp(iso)
        if published_ts is None:
            continue
        stable.append(
            {
                "tag": str(release.get("tag_name") or ""),
                "date": iso[5:10] if isinstance(iso, str) and len(iso) >= 10 else "",
                "published_ts": published_ts,
                "downloads": _release_downloads(release, asset_name),
            }
        )

    stable.sort(key=lambda item: item["published_ts"])
    total_downloads = sum(item["downloads"] for item in stable)

    live: list[dict[str, Any]] = []
    for index, current in enumerate(stable):
        next_ts = stable[index + 1]["published_ts"] if index + 1 < len(stable) else now_ts
        if now_ts - current["published_ts"] >= min_live_seconds and (
            next_ts - current["published_ts"] >= min_live_seconds
        ):
            live.append(current)

    live_filter_applied = len(live) >= min_points
    chosen = live if live_filter_applied else stable
    points = [
        {"tag": item["tag"], "date": item["date"], "downloads": item["downloads"]}
        for item in chosen
    ]

    return {
        "points": points,
        "total_downloads": total_downloads,
        "live_filter_applied": live_filter_applied,
    }


def _nice_step(max_value: float) -> int:
    if max_value <= 25:
        return 5
    if max_value <= 50:
        return 10
    if max_value <= 125:
        return 25
    if max_value <= 250:
        return 50
    if max_value <= 500:
        return 100
    if max_value <= 1000:
        return 200
    magnitude = 10 ** math.floor(math.log10(max_value / 5))
    return int(math.ceil(max_value / 5 / magnitude) * magnitude)


def _build_line_path(
    coords: Sequence[Mapping[str, Any]],
    plot_top: float,
    plot_bottom: float,
) -> str:
    if not coords:
        return ""
    if len(coords) < 3:
        return " ".join(
            f"{'M' if i == 0 else 'L'}{p['x']:.1f},{p['y']:.1f}" for i, p in enumerate(coords)
        )
    parts = [f"M{coords[0]['x']:.1f},{coords[0]['y']:.1f}"]
    last_index = len(coords) - 1
    for i in range(last_index):
        p0 = coords[max(0, i - 1)]
        p1 = coords[i]
        p2 = coords[i + 1]
        p3 = coords[min(last_index, i + 2)]
        cp1x = p1["x"] + (p2["x"] - p0["x"]) / 6
        cp1y = min(plot_bottom, max(plot_top, p1["y"] + (p2["y"] - p0["y"]) / 6))
        cp2x = p2["x"] - (p3["x"] - p1["x"]) / 6
        cp2y = min(plot_bottom, max(plot_top, p2["y"] - (p3["y"] - p1["y"]) / 6))
        parts.append(
            f"C{cp1x:.1f},{cp1y:.1f} {cp2x:.1f},{cp2y:.1f} {p2['x']:.1f},{p2['y']:.1f}"
        )
    return " ".join(parts)


def render_installs_svg(
    *,
    points: Sequence[Mapping[str, Any]],
    total_downloads: int,
    theme: str = "light",
    title: str = "Installs per release",
    subtitle: str = LIVE_SUBTITLE,
    width: int = 690,
    height: int = 220,
) -> str:
    """Render an installs-per-release SVG chart in the requested theme."""
    c = PALETTES.get(theme, PALETTES["light"])
    pad_top, pad_right, pad_bottom, pad_left = 54, 28, 42, 46
    plot_w = width - pad_left - pad_right
    plot_h = height - pad_top - pad_bottom
    plot_bottom = pad_top + plot_h

    pill_text = f"{total_downloads:,} total downloads"
    pill_w = max(138.0, len(pill_text) * 6.8 + 22.0)
    pill_x = width - 18.0 - pill_w

    if not points:
        body = (
            f'    <text x="{width / 2:.1f}" y="{pad_top + plot_h / 2:.1f}" '
            f'text-anchor="middle" fill="{c["subtitle"]}" font-size="12">'
            "Waiting for the first release</text>"
        )
    else:
        max_raw = max(max(int(p["downloads"]) for p in points), 10)
        step = _nice_step(max_raw)
        y_max = math.ceil((max_raw * 1.12) / step) * step

        inset = 20 if len(points) <= 12 else 10
        usable_w = max(1.0, plot_w - inset * 2)
        coords: list[dict[str, Any]] = []
        for i, point in enumerate(points):
            if len(points) == 1:
                x = pad_left + plot_w / 2
            else:
                x = pad_left + inset + (i / (len(points) - 1)) * usable_w
            y = plot_bottom - (int(point["downloads"]) / y_max) * plot_h
            coords.append(
                {
                    "tag": point["tag"],
                    "date": point.get("date", ""),
                    "downloads": int(point["downloads"]),
                    "x": x,
                    "y": y,
                }
            )

        grid_lines: list[str] = []
        for v in range(0, y_max + 1, step):
            y = plot_bottom - (v / y_max) * plot_h
            grid_lines.append(
                f'    <line x1="{pad_left}" y1="{y:.1f}" x2="{width - pad_right}" '
                f'y2="{y:.1f}" stroke="{c["grid"]}" stroke-width="1" />'
            )
            grid_lines.append(
                f'    <text x="{pad_left - 8}" y="{y + 3.5:.1f}" text-anchor="end" '
                f'fill="{c["axis"]}" font-size="10.5">{v}</text>'
            )

        line_path = _build_line_path(coords, pad_top, plot_bottom)
        area_path = (
            f"{line_path} L{coords[-1]['x']:.1f},{plot_bottom:.1f} "
            f"L{coords[0]['x']:.1f},{plot_bottom:.1f} Z"
            if len(coords) >= 2
            else ""
        )

        max_labels = 9
        stride = max(1, math.ceil(len(coords) / max_labels))
        show_dates = len(coords) <= 10
        x_labels: list[str] = []
        for i, p in enumerate(coords):
            show = i == 0 or i == len(coords) - 1 or i % stride == 0
            if not show:
                continue
            if i != len(coords) - 1 and coords[-1]["x"] - p["x"] < 52:
                continue
            tag_line = (
                f'    <text x="{p["x"]:.1f}" y="{plot_bottom + 17:.1f}" '
                f'text-anchor="middle" fill="{c["axis"]}" font-size="10.5">'
                f"{_escape_xml(p['tag'])}</text>"
            )
            if show_dates and p["date"]:
                date_line = (
                    f'\n    <text x="{p["x"]:.1f}" y="{plot_bottom + 30:.1f}" '
                    f'text-anchor="middle" fill="{c["axis"]}" font-size="9.5" opacity="0.72">'
                    f"{_escape_xml(p['date'])}</text>"
                )
                x_labels.append(tag_line + date_line)
            else:
                x_labels.append(tag_line)

        show_all_values = len(coords) <= 12
        dot_radius = 2.8 if len(coords) > 16 else 4.2
        dots: list[str] = []
        for i, p in enumerate(coords):
            show_val = show_all_values or i == len(coords) - 1 or p["downloads"] == max_raw
            circle = (
                f'    <circle cx="{p["x"]:.1f}" cy="{p["y"]:.1f}" r="{dot_radius}" '
                f'fill="{c["line"]}" stroke="{c["dot_stroke"]}" stroke-width="1.8" />'
            )
            if show_val:
                label = (
                    f'\n    <text x="{p["x"]:.1f}" y="{p["y"] - 9:.1f}" '
                    f'text-anchor="middle" fill="{c["value"]}" font-size="11" font-weight="600">'
                    f"{p['downloads']}</text>"
                )
                dots.append(circle + label)
            else:
                dots.append(circle)

        body_parts = [
            *grid_lines,
            f'    <path d="{area_path}" fill="url(#installs-grad-{theme})" />' if area_path else "",
            (
                f'    <path d="{line_path}" fill="none" stroke="{c["line"]}" '
                'stroke-width="2.4" stroke-linejoin="round" stroke-linecap="round" />'
                if line_path
                else ""
            ),
            *dots,
            *x_labels,
        ]
        body = "\n".join(part for part in body_parts if part)

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}" role="img" aria-label="{_escape_xml(title)}">\n'
        "  <defs>\n"
        f'    <linearGradient id="installs-grad-{theme}" x1="0" y1="0" x2="0" y2="1">\n'
        f'      <stop offset="0%" stop-color="{c["fill_top"]}" />\n'
        f'      <stop offset="100%" stop-color="{c["fill_bot"]}" />\n'
        "    </linearGradient>\n"
        "  </defs>\n"
        f'  <rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="10" '
        f'fill="{c["bg"]}" stroke="{c["border"]}" />\n'
        '  <g font-family="-apple-system, BlinkMacSystemFont, \'Segoe UI\', Helvetica, Arial, sans-serif">\n'
        f'    <text x="18" y="24" fill="{c["title"]}" font-size="13.5" font-weight="600">'
        f"{_escape_xml(title)}</text>\n"
        f'    <text x="18" y="40" fill="{c["subtitle"]}" font-size="11">'
        f"{_escape_xml(subtitle)}</text>\n"
        f'    <rect x="{pill_x:.1f}" y="13" width="{pill_w:.1f}" height="22" rx="11" '
        f'fill="{c["pill_bg"]}" stroke="{c["pill_border"]}" />\n'
        f'    <text x="{pill_x + pill_w / 2:.1f}" y="27.5" text-anchor="middle" '
        f'fill="{c["pill_text"]}" font-size="11" font-weight="600">'
        f"{_escape_xml(pill_text)}</text>\n"
        f"{body}\n"
        "  </g>\n"
        "</svg>\n"
    )


def fetch_all_releases(repo: str, token: str = "") -> list[dict[str, Any]]:
    """Fetch all GitHub releases for ``repo`` via the REST API."""
    releases: list[dict[str, Any]] = []
    page = 1
    while True:
        url = f"https://api.github.com/repos/{repo}/releases?per_page=100&page={page}"
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "better-xiaomi-cloud-map-extractor-installs-chart",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=30) as response:
            batch = json.loads(response.read().decode("utf-8"))
        if not isinstance(batch, list) or not batch:
            break
        releases.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    return releases


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate light and dark installs SVG charts.")
    parser.add_argument(
        "--repo",
        default=os.environ.get("GITHUB_REPOSITORY") or DEFAULT_REPO,
        help="GitHub repository in owner/name form.",
    )
    parser.add_argument(
        "--asset",
        default=os.environ.get("INSTALLS_CHART_ASSET") or DEFAULT_ASSET,
        help="Release asset filename to count downloads for.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "docs" / "media",
        help="Directory where installs-light.svg and installs-dark.svg are written.",
    )
    args = parser.parse_args(argv)

    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    releases = fetch_all_releases(args.repo, token)
    selected = select_chart_releases(releases, asset_name=args.asset)
    points = selected["points"]
    total_downloads = selected["total_downloads"]
    live_filter_applied = selected["live_filter_applied"]

    args.output_dir.mkdir(parents=True, exist_ok=True)
    for theme in ("light", "dark"):
        svg = render_installs_svg(
            points=points,
            total_downloads=total_downloads,
            theme=theme,
            subtitle=LIVE_SUBTITLE if live_filter_applied else ALL_STABLE_SUBTITLE,
        )
        (args.output_dir / f"installs-{theme}.svg").write_text(svg, encoding="utf-8")

    if live_filter_applied:
        scope = f"{len(points)} release(s) live >= 24h"
    else:
        scope = (
            f"{len(points)} stable release(s) (fewer than {MIN_CHART_POINTS} live >= 24h, "
            "showing all)"
        )
    print(f"Installs chart updated: {scope}, {total_downloads} total downloads.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

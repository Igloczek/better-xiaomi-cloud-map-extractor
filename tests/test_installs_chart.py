"""Tests for scripts/update_installs_chart.py.

Ported from the map card's ``test/installs-chart.test.ts``: both projects draw the same chart.
"""

from __future__ import annotations

from datetime import UTC, datetime
import importlib.util
from pathlib import Path
from typing import Any

SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "update_installs_chart.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("update_installs_chart", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CHART = _load_module()
NOW = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)
ASSET = "better_xiaomi_cloud_map_extractor.zip"


def _release(
    tag: str,
    published_at: str,
    downloads: int,
    **overrides: Any,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "tag_name": tag,
        "published_at": published_at,
        "draft": False,
        "prerelease": False,
        "assets": [{"name": ASSET, "download_count": downloads}],
    }
    data.update(overrides)
    return data


def test_select_chart_releases_keeps_only_stable_releases_latest_for_24h() -> None:
    releases = [
        _release("v1.18.0", "2026-12-01T16:00:00Z", 159),  # <24h old -> excluded
        _release("v1.17.1", "2026-12-01T14:00:00Z", 12),  # superseded in 2h -> excluded
        _release("v1.17.0", "2026-11-29T13:00:00Z", 199),  # live 49h -> included
        _release("v1.16.1-beta.1", "2026-11-28T10:00:00Z", 50, prerelease=True),  # prerelease
        _release("v1.16.1", "2026-11-27T20:30:00Z", 137),  # live 40.5h -> included
        _release("v1.16.0", "2026-11-27T20:00:00Z", 5),  # superseded in 30m -> excluded
        _release("v1.15.0-draft", "2026-11-26T00:00:00Z", 99, draft=True),  # draft
        _release("v1.14.0", "2026-11-25T10:00:00Z", 74),  # live 58h -> included
    ]

    result = CHART.select_chart_releases(releases, now=NOW)

    # Only three releases pass, and still only those three are plotted: no fallback to
    # every stable release, exactly like the card's chart.
    assert result["points"] == [
        {"tag": "v1.14.0", "date": "11-25", "downloads": 74},
        {"tag": "v1.16.1", "date": "11-27", "downloads": 137},
        {"tag": "v1.17.0", "date": "11-29", "downloads": 199},
    ]
    # Total includes every stable release (including <24h and superseded), excluding drafts/prereleases.
    assert result["total_downloads"] == 159 + 12 + 199 + 137 + 5 + 74


def test_select_chart_releases_ignores_unrelated_assets() -> None:
    releases = [
        _release(
            "v1.0.0",
            "2026-11-10T00:00:00Z",
            42,
            assets=[
                {"name": ASSET, "download_count": 42},
                {"name": "source.zip", "download_count": 500},
            ],
        )
    ]

    result = CHART.select_chart_releases(releases, now=NOW)

    assert result["points"] == [{"tag": "v1.0.0", "date": "11-10", "downloads": 42}]
    assert result["total_downloads"] == 42


def test_render_installs_svg_light_and_dark() -> None:
    points = [
        {"tag": "v1.10.0", "date": "11-16", "downloads": 29},
        {"tag": "v1.14.0", "date": "11-25", "downloads": 74},
        {"tag": "v1.17.0", "date": "11-29", "downloads": 199},
    ]

    for theme in ("light", "dark"):
        svg = CHART.render_installs_svg(points=points, total_downloads=876, theme=theme)
        assert "<svg " in svg
        assert "876 total downloads" in svg
        assert "Stable releases live ≥ 24h · updated daily" in svg
        assert "v1.10.0" in svg
        assert "v1.17.0" in svg
        # Every point carries its value above and its MM-DD date under the version.
        for point in points:
            assert f">{point['downloads']}<" in svg
            assert f">{point['date']}<" in svg
        assert "NaN" not in svg
        assert "Infinity" not in svg


def test_render_installs_svg_handles_zero_one_and_many_points() -> None:
    empty = CHART.render_installs_svg(points=[], total_downloads=0, theme="light")
    assert "Waiting for the first release to reach 24 hours" in empty
    assert "NaN" not in empty

    single = CHART.render_installs_svg(
        points=[{"tag": "v1.0.0", "date": "11-14", "downloads": 25}],
        total_downloads=25,
        theme="dark",
    )
    assert "v1.0.0" in single
    assert ">25<" in single
    assert "NaN" not in single

    many = [
        {"tag": f"v1.{i}.0", "date": f"11-{(i % 28) + 1:02d}", "downloads": (i + 1) * 15}
        for i in range(24)
    ]
    dense = CHART.render_installs_svg(points=many, total_downloads=4500, theme="light")
    assert "v1.0.0" in dense
    assert "v1.23.0" in dense
    assert "NaN" not in dense


def test_main_plots_only_releases_live_24h(tmp_path, monkeypatch, capsys) -> None:
    releases = [
        _release("v1.0.2", "2026-11-01T12:00:00Z", 7),  # latest since -> included
        _release("v1.0.1", "2026-11-01T11:00:00Z", 10),  # superseded in 1h -> excluded
        _release("v1.0.0", "2026-10-01T00:00:00Z", 5),  # live a month -> included
    ]
    monkeypatch.setattr(CHART, "fetch_all_releases", lambda repo, token="": releases)

    assert CHART.main(["--output-dir", str(tmp_path)]) == 0

    out = capsys.readouterr().out
    assert "2 release(s) live >= 24h, 22 total downloads" in out
    for theme in ("light", "dark"):
        svg = (tmp_path / f"installs-{theme}.svg").read_text(encoding="utf-8")
        assert "Stable releases live ≥ 24h · updated daily" in svg
        assert svg.count("<circle") == 2
        assert ">v1.0.0<" in svg
        assert ">v1.0.2<" in svg
        assert ">v1.0.1<" not in svg

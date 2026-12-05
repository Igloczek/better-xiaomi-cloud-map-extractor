"""Tests for scripts/update_installs_chart.py."""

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
        "assets": [
            {
                "name": "better_xiaomi_cloud_map_extractor.zip",
                "download_count": downloads,
            }
        ],
    }
    data.update(overrides)
    return data


def test_select_chart_releases_keeps_only_stable_live_24h() -> None:
    releases = [
        _release("v1.0.10", "2026-12-01T16:00:00Z", 159),  # <24h old -> excluded
        _release("v1.0.9", "2026-12-01T14:00:00Z", 12),  # superseded in 2h -> excluded
        _release("v1.0.8", "2026-11-29T13:00:00Z", 199),  # live 49h -> included
        _release("v1.0.8-beta.1", "2026-11-28T10:00:00Z", 50, prerelease=True),  # prerelease
        _release("v1.0.7", "2026-11-27T20:30:00Z", 137),  # live 40.5h -> included
        _release("v1.0.6", "2026-11-27T20:00:00Z", 5),  # superseded in 30m -> excluded
        _release("v1.0.5-draft", "2026-11-26T00:00:00Z", 99, draft=True),  # draft
        _release("v1.0.4", "2026-11-25T10:00:00Z", 74),  # live 58h -> included
        _release("v1.0.3", "2026-11-23T10:00:00Z", 61),  # live 48h -> included
        _release("v1.0.2", "2026-11-21T10:00:00Z", 33),  # live 48h -> included
    ]

    result = CHART.select_chart_releases(releases, now=NOW)

    # Five releases pass the 24h filter, so it applies (no fallback to all stable).
    assert result["live_filter_applied"] is True
    assert result["points"] == [
        {"tag": "v1.0.2", "date": "11-21", "downloads": 33},
        {"tag": "v1.0.3", "date": "11-23", "downloads": 61},
        {"tag": "v1.0.4", "date": "11-25", "downloads": 74},
        {"tag": "v1.0.7", "date": "11-27", "downloads": 137},
        {"tag": "v1.0.8", "date": "11-29", "downloads": 199},
    ]
    # Total includes every stable release (including <24h and superseded), excluding drafts/prereleases.
    assert result["total_downloads"] == 159 + 12 + 199 + 137 + 5 + 74 + 61 + 33


def test_select_chart_releases_filters_asset_name() -> None:
    releases = [
        _release(
            "v1.0.0",
            "2026-11-10T00:00:00Z",
            42,
            assets=[
                {"name": "better_xiaomi_cloud_map_extractor.zip", "download_count": 42},
                {"name": "source.zip", "download_count": 500},
            ],
        )
    ]

    result = CHART.select_chart_releases(releases, now=NOW)

    assert result["points"] == [{"tag": "v1.0.0", "date": "11-10", "downloads": 42}]
    assert result["total_downloads"] == 42


def test_render_installs_svg_light_and_dark() -> None:
    points = [
        {"tag": "v1.0.4", "date": "11-25", "downloads": 29},
        {"tag": "v1.0.7", "date": "11-27", "downloads": 74},
        {"tag": "v1.0.8", "date": "11-29", "downloads": 199},
    ]

    for theme in ("light", "dark"):
        svg = CHART.render_installs_svg(points=points, total_downloads=876, theme=theme)
        assert "<svg " in svg
        assert f'id="installs-grad-{theme}"' in svg
        assert "876 total downloads" in svg
        assert "v1.0.4" in svg
        assert "v1.0.8" in svg
        assert ">199<" in svg
        assert "NaN" not in svg
        assert "Infinity" not in svg


def test_render_installs_svg_handles_zero_one_and_many_points() -> None:
    empty = CHART.render_installs_svg(points=[], total_downloads=0, theme="light")
    assert "Waiting for the first release" in empty
    assert "0 total downloads" in empty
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
        {
            "tag": f"v1.{i}.0",
            "date": f"11-{(i % 28) + 1:02d}",
            "downloads": (i + 1) * 15,
        }
        for i in range(24)
    ]
    dense = CHART.render_installs_svg(points=many, total_downloads=4500, theme="light")
    assert "4,500 total downloads" in dense
    assert "v1.0.0" in dense
    assert "v1.23.0" in dense
    assert "NaN" not in dense


def test_select_chart_releases_falls_back_to_all_stable_below_min_points() -> None:
    releases = [
        _release("v1.0.13", "2026-12-02T08:00:00Z", 40),  # <24h old
        _release("v1.0.12", "2026-12-01T20:00:00Z", 30),  # superseded in 12h
        _release("v1.0.12-beta.1", "2026-12-01T10:00:00Z", 9, prerelease=True),
        _release("v1.0.11", "2026-12-01T09:00:00Z", 20),  # superseded in 11h
        _release("v1.0.10", "2026-11-28T09:00:00Z", 10),  # live 72h -> passes filter
    ]

    result = CHART.select_chart_releases(releases, now=NOW)

    assert result["points"] == [
        {"tag": "v1.0.10", "date": "11-28", "downloads": 10},
        {"tag": "v1.0.11", "date": "12-01", "downloads": 20},
        {"tag": "v1.0.12", "date": "12-01", "downloads": 30},
        {"tag": "v1.0.13", "date": "12-02", "downloads": 40},
    ]
    assert result["live_filter_applied"] is False
    assert result["total_downloads"] == 100


def test_main_reports_fallback_truthfully(tmp_path, monkeypatch, capsys) -> None:
    releases = [
        _release("v1.0.1", "2026-11-01T00:00:00Z", 10),
        _release("v1.0.0", "2026-10-01T00:00:00Z", 5),
    ]
    monkeypatch.setattr(CHART, "fetch_all_releases", lambda repo, token="": releases)

    assert CHART.main(["--output-dir", str(tmp_path)]) == 0

    out = capsys.readouterr().out
    assert "release(s) live >= 24h" not in out
    assert "2 stable release(s)" in out
    assert "showing all" in out
    light = (tmp_path / "installs-light.svg").read_text(encoding="utf-8")
    assert "All stable releases" in light
    assert "live ≥ 24h" not in light
    assert light.count("<circle") == 2

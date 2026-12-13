"""Pre-release tags load in Home Assistant and HACS offers the next stable over them.

`.github/workflows/release.yaml` writes a release tag without its `v` into `manifest.json`. An issue's
alpha (`vX.Y.0-alpha.<issue>.<n>`, built from an unmerged fix branch) and a beta from `master`
(`vX.Y.0-beta.N`) must both pass Home Assistant's version check, or the custom integration is blocked
from loading. HACS (and the update entity) compare versions with AwesomeVersion: someone on an alpha
or a beta must be offered the stable release it leads to, and the alpha must read newer than the
stable release it was built after.
"""

from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path
from types import ModuleType

import pytest
from awesomeversion import AwesomeVersion
from homeassistant.core import HomeAssistant
from homeassistant.loader import Integration

ROOT = Path(__file__).parents[1]
DOMAIN = "better_xiaomi_cloud_map_extractor"
WORKFLOW = ROOT / ".github" / "workflows" / "release.yaml"


def _resolve(hass: HomeAssistant, tmp_path: Path, version: str) -> Integration | None:
    component = tmp_path / "custom_components" / DOMAIN
    shutil.copytree(ROOT / "custom_components" / DOMAIN, component, ignore=shutil.ignore_patterns("__pycache__"))
    manifest = json.loads((component / "manifest.json").read_text())
    manifest["version"] = version
    (component / "manifest.json").write_text(json.dumps(manifest))
    root = ModuleType("custom_components")
    root.__path__ = [str(tmp_path / "custom_components")]
    return Integration.resolve_from_root(hass, root, DOMAIN)


@pytest.mark.parametrize("tag", ["v1.2.0-alpha.80.1", "v1.2.0-alpha.80.10", "v1.2.0-beta.8", "v1.2.0", "v1.1.3"])
async def test_release_tag_loads_as_a_custom_integration(hass: HomeAssistant, tmp_path: Path, tag: str) -> None:
    # The release workflow strips the leading `v` from the tag.
    assert 'version="${version#v}"' in WORKFLOW.read_text()
    integration = _resolve(hass, tmp_path, tag.removeprefix("v"))

    assert integration is not None
    assert integration.version == AwesomeVersion(tag.removeprefix("v"))


async def test_an_invalid_version_is_blocked(
    hass: HomeAssistant, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Control: the check above can fail. Home Assistant blocks a version it cannot parse."""
    with caplog.at_level(logging.ERROR):
        assert _resolve(hass, tmp_path, "1.2.0 alpha 80") is None
    assert "does not have a valid version key" in caplog.text


@pytest.mark.parametrize("pre", ["1.2.0-alpha.80.1", "1.2.0-alpha.80.10", "1.2.0-alpha.130.1", "1.2.0-beta.8"])
def test_pre_release_sits_between_the_stable_releases(pre: str) -> None:
    assert AwesomeVersion("1.1.2") < AwesomeVersion(pre) < AwesomeVersion("1.2.0")
    assert AwesomeVersion(pre) < AwesomeVersion("1.2.1")

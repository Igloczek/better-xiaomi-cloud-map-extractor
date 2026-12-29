"""Shared fixtures.

The Xiaomi cloud and the vacuum are never contacted: the config flow talks to a mocked
`XiaomiCloudClient`, and setup uses a mocked `XiaomiCloudMapExtractorConnector`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.data_entry_flow import FlowManager, FlowResultType
from homeassistant import block_async_io

from custom_components.better_xiaomi_cloud_map_extractor.connector.model import (
    XiaomiCloudMapExtractorConnectorStatus,
    XiaomiCloudMapExtractorData,
)

from .original_entries import ALL_SHAPES, SHAPES_WITH_MAC, OriginalShape
from .entries import make_device
from .fake_xiaomi import FakeXiaomiCloud
from .translations import _placeholders, assert_renders, TRANSLATIONS


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Load custom_components/ in every test."""








@pytest.fixture(autouse=True)
def flow_results_render() -> Generator[None]:
    """Checks every config, options and repair flow result of this integration against translations/en.json."""
    from homeassistant.components.repairs import RepairsFlow
    from homeassistant.helpers import issue_registry as ir

    from custom_components.better_xiaomi_cloud_map_extractor.const import DOMAIN
    from custom_components.better_xiaomi_cloud_map_extractor.config_flow import XiaomiCloudMapExtractorFlowHandler
    from custom_components.better_xiaomi_cloud_map_extractor.options_flow import (
        XiaomiCloudMapExtractorOptionsFlowHandler,
    )

    handle_step = FlowManager._async_handle_step

    async def checked(self, flow, step_id, user_input):
        result = await handle_step(self, flow, step_id, user_input)
        if isinstance(flow, XiaomiCloudMapExtractorOptionsFlowHandler):
            assert_renders(TRANSLATIONS["options"], result)
        elif isinstance(flow, XiaomiCloudMapExtractorFlowHandler):
            assert_renders(TRANSLATIONS["config"], result)
        elif isinstance(flow, RepairsFlow) and flow.handler == DOMAIN:
            issue = ir.async_get(flow.hass).async_get_issue(DOMAIN, flow.issue_id)
            if issue is not None and result["type"] is not FlowResultType.CREATE_ENTRY:
                fix_flow = TRANSLATIONS["issues"].get(issue.translation_key, {}).get("fix_flow")
                assert fix_flow is not None, f"issue {issue.translation_key!r} has no fix_flow texts"
                assert_renders(fix_flow, result)
        return result

    with patch.object(FlowManager, "_async_handle_step", checked):
        yield


@pytest.fixture(autouse=True)
def issues_render() -> Generator[None]:
    """Every Repairs issue this integration raises is translated and gets each placeholder it uses.

    Issues were not checked like flow results are; a missing placeholder shows a raw `{name}` in
    Repairs.
    """
    from homeassistant.helpers.issue_registry import IssueRegistry

    from custom_components.better_xiaomi_cloud_map_extractor.const import DOMAIN

    get_or_create = IssueRegistry.async_get_or_create

    def checked(self, domain, issue_id, *args, **kwargs):
        if domain == DOMAIN:
            key = kwargs["translation_key"]
            texts = TRANSLATIONS["issues"].get(key)
            assert texts is not None, f"issue {key!r} is not translated"
            used = [texts.get("title", ""), texts.get("description", "")]
            for step in texts.get("fix_flow", {}).get("step", {}).values():
                used += [step.get("title", ""), step.get("description", "")]
            provided = set(kwargs.get("translation_placeholders") or {})
            missing = set().union(*(_placeholders(text) for text in used)) - provided
            assert not missing, f"issue {key!r} lacks placeholders {sorted(missing)}"
        return get_or_create(self, domain, issue_id, *args, **kwargs)

    with patch.object(IssueRegistry, "async_get_or_create", checked):
        yield


@pytest.fixture(autouse=True)
def map_name_reask_waits(request: pytest.FixtureRequest) -> Generator[list[float]]:
    """The short waits between map-name re-asks inside one update (`NOT_UPLOADED_REASK`), without sleeping.

    In a test with `freezer` the clock moves on by each wait, so a fake vacuum's upload
    (`FakeLanVacuum.roborock_upload_seconds`) completes during the re-asks as it would on real hardware.
    Yields the waits taken.
    """
    freezer = request.getfixturevalue("freezer") if "freezer" in request.fixturenames else None
    waits: list[float] = []

    async def wait(delay: float) -> None:
        waits.append(delay)
        if freezer is not None:
            freezer.tick(delay)
        await asyncio.sleep(0)

    with patch(
        "custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.base.vacuum_base._reask_sleep",
        wait,
    ):
        yield waits


@pytest.fixture(autouse=True)
def detect_blocking_calls() -> Generator[None]:
    """Home Assistant's "Detected blocking call" check, as a running instance has it.

    Only `bootstrap` turns it on, so the test harness runs without it. Here a blocking call
    (`time.sleep`, `open`, ...) made on the event loop from the integration raises, like it
    logs on a real installation. `tests/fake_miio.py` blocks like a LAN round trip does.
    """
    block_async_io.enable()
    yield
    for blocked in block_async_io._BLOCKED_CALLS.calls:
        setattr(blocked.object, blocked.function, blocked.original_func)
    block_async_io._BLOCKED_CALLS.calls.clear()


@pytest.fixture(autouse=True)
def strict_fake_cloud() -> Generator[None]:
    """Fails a test whose fake Xiaomi cloud saw a request aiohttp or Xiaomi would refuse.

    The connector reads most errors as an outage, so a request on a detached session or without the
    headers Xiaomi needs would otherwise pass as "Xiaomi did not answer" (tests/fake_xiaomi.py).
    """
    from .fake_xiaomi import FakeXiaomiCloud

    FakeXiaomiCloud.created.clear()
    yield
    clouds, FakeXiaomiCloud.created[:] = list(FakeXiaomiCloud.created), []
    violations = [violation for cloud in clouds for violation in cloud.violations]
    assert not violations, f"requests the real cloud would refuse: {violations}"




@pytest.fixture
def cloud_connector() -> Generator[MagicMock]:
    """The cloud connector the config flow creates, logged in with one vacuum."""
    with patch(
        "custom_components.better_xiaomi_cloud_map_extractor.flow.login.XiaomiCloudClient",
        autospec=True,
    ) as connector_class:
        connector = connector_class.return_value
        connector.login_with_credentials = AsyncMock(return_value="user_id")
        connector.get_devices = AsyncMock(return_value=[make_device()])
        connector.to_config = MagicMock(return_value=None)
        yield connector


@pytest.fixture
def flow_cloud() -> Generator[FakeXiaomiCloud]:
    """The fake Xiaomi cloud the config flow logs in to: the password is accepted and the account's
    home in `de` lists the vacuum of `tests/const.py`; the other regions have no homes.

    Unlike `cloud_connector`, the flow runs the real `XiaomiCloudClient`, so what the cloud lists
    (an odd token, a device without a MAC) reaches the flow the way it does on an installation.
    """
    from custom_components.better_xiaomi_cloud_map_extractor.connector.xiaomi_cloud.const import AVAILABLE_SERVERS

    from .cloud import device_listing, list_devices_in
    from .fake_xiaomi import api_host

    cloud = FakeXiaomiCloud()
    list_devices_in(cloud, "de", device_listing())
    cloud.pass_token_login(accepted=False)
    cloud.password_login("ok")
    cloud.sts_issuing("flow-service-token")
    for server in AVAILABLE_SERVERS:
        if ("POST", f"{api_host(server)}/v2/homeroom/gethome") not in cloud.routes:
            cloud.encrypted_api("/v2/homeroom/gethome", {"result": {"homelist": []}}, server=server)
    with patch(
        "custom_components.better_xiaomi_cloud_map_extractor.flow.login.async_create_clientsession",
        lambda hass: cloud.session_creator(),
    ):
        yield cloud


@pytest.fixture
def no_store() -> Generator[AsyncMock]:
    """Skip persisting the cloud session; the flow tests do not read it back.

    New setup saves it in flow/vacuum.py, reauth in flow/reauth.py: one mock sees both."""
    save = AsyncMock(return_value=True)
    with (
        patch("custom_components.better_xiaomi_cloud_map_extractor.flow.vacuum.save_connector_config", new=save),
        patch("custom_components.better_xiaomi_cloud_map_extractor.flow.reauth.save_connector_config", new=save),
    ):
        yield save


@pytest.fixture
def map_connector() -> Generator[MagicMock]:
    """The runtime connector used by the coordinator; returns an empty, healthy map."""
    with patch(
        "custom_components.better_xiaomi_cloud_map_extractor.XiaomiCloudMapExtractorConnector",
        autospec=True,
    ) as connector_class:
        connector = connector_class.return_value
        connector.get_data = AsyncMock(
            return_value=XiaomiCloudMapExtractorData(status=XiaomiCloudMapExtractorConnectorStatus.OK)
        )
        connector.is_auto_updating = MagicMock(return_value=True)
        connector.retry_after = MagicMock(return_value=None)
        connector.cloud_map_answered = False
        connector.map_source = connector.listed_vacuum = make_device()
        from custom_components.better_xiaomi_cloud_map_extractor.connector.health import HealthRecorder

        connector.health = HealthRecorder()
        yield connector


@pytest.fixture
def setup_vacuum(hass, caplog: pytest.LogCaptureFixture):
    """Sets up a vacuum of one vendor at home, on the real connector (tests/vacuum_home.py)."""
    from .vacuum_home import vacuum_homes

    with vacuum_homes(hass, caplog) as make:
        yield make


@pytest.fixture
def no_map_parsing() -> Generator[None]:
    """Map parsing is not under test; the session handling around the download is."""
    from custom_components.better_xiaomi_cloud_map_extractor.connector.vacuums.vacuum_viomi import ViomiCloudVacuum

    with (
        patch.object(ViomiCloudVacuum, "decode_and_parse", return_value=MagicMock()),
        patch("custom_components.better_xiaomi_cloud_map_extractor.connector.to_image", return_value=b"png"),
    ):
        yield


@pytest.fixture(params=ALL_SHAPES, ids=lambda shape: shape.name)
def original_shape(request: pytest.FixtureRequest) -> OriginalShape:
    """Every shape of entry the original integration leaves behind (tests/original_entries.py)."""
    return request.param


@pytest.fixture(params=SHAPES_WITH_MAC, ids=lambda shape: shape.name)
def original_with_mac(request: pytest.FixtureRequest) -> OriginalShape:
    """Original entries that know their vacuum's MAC, so they have entities and a device."""
    return request.param

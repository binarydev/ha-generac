"""Tests for Generac API Client."""
import asyncio
import json
from unittest.mock import AsyncMock
from unittest.mock import MagicMock

import aiohttp
import pytest
from custom_components.generac import api as api_module
from custom_components.generac.api import GeneracApiClient
from custom_components.generac.api import GeneracApiError
from custom_components.generac.api import InvalidCredentialsException
from custom_components.generac.api import SessionExpiredException
from custom_components.generac.auth import InvalidGrantError
from custom_components.generac.auth import REQUEST_TIMEOUT
from custom_components.generac.const import ALLOWED_DEVICES
from custom_components.generac.const import API_BASE
from custom_components.generac.const import DEVICE_TYPE_GENERATOR
from custom_components.generac.const import DEVICE_TYPE_PROPANE_MONITOR
from custom_components.generac.const import DEVICE_TYPE_UNKNOWN
from custom_components.generac.const import EXERCISE_SCHEDULE_MIN_INTERVAL_SECONDS
from custom_components.generac.const import MAINTENANCE_DETAILS_MIN_INTERVAL_SECONDS
from custom_components.generac.const import SPECIFICATIONS_MIN_INTERVAL_SECONDS
from custom_components.generac.const import STATUS_HISTORY_MIN_INTERVAL_SECONDS
from custom_components.generac.const import WARRANTY_MIN_INTERVAL_SECONDS
from custom_components.generac.models import Apparatus
from custom_components.generac.models import ApparatusDetail
from custom_components.generac.models import Item


def _acm(response):
    """Wrap a mock response so it works with `async with session.get(...)`.

    aiohttp's `ClientSession.get()` is a regular function that returns an
    object supporting the async context manager protocol, NOT a coroutine.
    Using `AsyncMock()` for `session.get` would make `.get(...)` return a
    coroutine, which breaks `async with`. Instead, `session.get` is a plain
    `MagicMock` whose return value is wrapped here as an async-cm yielding
    `response` from `__aenter__`.
    """
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=response)
    cm.__aexit__ = AsyncMock(return_value=None)
    return cm


def _acm_raising(exc):
    """An async-cm whose __aenter__ raises, like a timeout mid-request."""
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(side_effect=exc)
    cm.__aexit__ = AsyncMock(return_value=None)
    return cm


@pytest.fixture(autouse=True)
def no_retry_delay(monkeypatch):
    """Keep the transient-failure retry from sleeping in tests."""
    monkeypatch.setattr(api_module, "REQUEST_RETRY_DELAY", 0)


def _ok(payload):
    """A 200 JSON response."""
    response = AsyncMock(status=200)
    response.headers = {"Content-Type": "application/json"}
    response.json = AsyncMock(return_value=payload)
    return response


@pytest.fixture
def mock_session():
    """Fixture for aiohttp ClientSession."""
    session = MagicMock()
    session.get = MagicMock()
    return session


@pytest.fixture
def mock_auth():
    """Fixture for a GeneracAuth-like double that hands out a static AT."""
    auth = MagicMock()
    auth.ensure_access_token = AsyncMock(return_value="fake-at")
    auth.force_refresh = AsyncMock(return_value="fresh-at")
    return auth


@pytest.fixture
def client(mock_session, mock_auth):
    """Fixture for GeneracApiClient."""
    return GeneracApiClient(mock_session, mock_auth)


async def test_init(mock_session, mock_auth):
    """Test the __init__ method binds the session + auth handle."""
    client = GeneracApiClient(mock_session, mock_auth)
    assert client._session is mock_session
    assert client._auth is mock_auth


async def test_get_endpoint_uses_bearer_and_v6_base(client, mock_session, mock_auth):
    """The Bearer token from auth.ensure_access_token() is on every request."""
    response = AsyncMock(status=200)
    response.headers = {"Content-Type": "application/json"}
    response.json = AsyncMock(return_value={"key": "value"})
    mock_session.get.return_value = _acm(response)

    result = await client.get_endpoint("/test")
    assert result == {"key": "value"}

    mock_auth.ensure_access_token.assert_awaited_once()
    mock_auth.force_refresh.assert_not_awaited()
    args, kwargs = mock_session.get.call_args
    assert API_BASE == "https://app.mobilelinkgen.com/api/v6"
    assert args[0] == f"{API_BASE}/test"
    assert kwargs["headers"]["Authorization"] == "Bearer fake-at"
    assert kwargs["headers"]["Accept"] == "application/json"
    assert kwargs["timeout"] is REQUEST_TIMEOUT


async def test_get_endpoint_no_content(client, mock_session):
    """204 No Content returns None."""
    mock_session.get.return_value = _acm(AsyncMock(status=204))
    result = await client.get_endpoint("/test")
    assert result is None


async def test_get_endpoint_401_forces_one_refresh_and_retries(
    client, mock_session, mock_auth
):
    """A 401 forces one token refresh, then the request is retried with it."""
    mock_session.get.side_effect = [
        _acm(AsyncMock(status=401)),
        _acm(_ok({"key": "value"})),
    ]

    assert await client.get_endpoint("/test") == {"key": "value"}

    mock_auth.force_refresh.assert_awaited_once_with("fake-at")
    assert mock_session.get.call_count == 2
    first, second = mock_session.get.call_args_list
    assert first.kwargs["headers"]["Authorization"] == "Bearer fake-at"
    assert second.kwargs["headers"]["Authorization"] == "Bearer fresh-at"


async def test_get_endpoint_session_expired_401(client, mock_session, mock_auth):
    """A 401 that persists after the forced refresh raises SessionExpiredException."""
    mock_session.get.return_value = _acm(AsyncMock(status=401))
    with pytest.raises(SessionExpiredException, match="after token refresh"):
        await client.get_endpoint("/test")
    mock_auth.force_refresh.assert_awaited_once()
    assert mock_session.get.call_count == 2


async def test_get_endpoint_401_invalid_grant_is_not_wrapped(
    client, mock_session, mock_auth
):
    """A rejected refresh token during the forced refresh must stay an auth error.

    Regression: the original patch called force_refresh() inside the
    transport `except Exception` block, so this surfaced as IOError and the
    coordinator never started reauth.
    """
    mock_session.get.return_value = _acm(AsyncMock(status=401))
    mock_auth.force_refresh = AsyncMock(side_effect=InvalidGrantError("rt revoked"))

    with pytest.raises(InvalidCredentialsException) as exc_info:
        await client.get_endpoint("/test")
    assert not isinstance(exc_info.value, OSError)
    assert isinstance(exc_info.value.__cause__, InvalidGrantError)
    assert mock_session.get.call_count == 1


async def test_get_endpoint_401_transient_refresh_failure_propagates(
    client, mock_session, mock_auth
):
    """A token-endpoint outage during the forced refresh keeps its own type."""
    mock_session.get.return_value = _acm(AsyncMock(status=401))
    mock_auth.force_refresh = AsyncMock(
        side_effect=RuntimeError("token refresh failed: 503")
    )

    with pytest.raises(RuntimeError, match="503"):
        await client.get_endpoint("/test")


async def test_get_endpoint_server_error(client, mock_session):
    """Non-2xx non-204 non-401 still raises SessionExpiredException."""
    mock_session.get.return_value = _acm(AsyncMock(status=500))
    with pytest.raises(SessionExpiredException):
        await client.get_endpoint("/test")


async def test_get_endpoint_io_error_on_timeout(client, mock_session):
    """A timeout that repeats on the single retry becomes IOError."""
    mock_session.get.side_effect = asyncio.TimeoutError
    with pytest.raises(IOError, match="after retry"):
        await client.get_endpoint("/test")
    assert mock_session.get.call_count == 2


async def test_get_endpoint_timeout_then_success(client, mock_session, mock_auth):
    """One timeout is retried once and the second response is returned."""
    mock_session.get.side_effect = [
        _acm_raising(asyncio.TimeoutError()),
        _acm(_ok({"key": "value"})),
    ]
    assert await client.get_endpoint("/test") == {"key": "value"}
    assert mock_session.get.call_count == 2
    mock_auth.force_refresh.assert_not_awaited()


@pytest.mark.parametrize(
    "error",
    [
        aiohttp.ServerDisconnectedError(),
        aiohttp.ClientConnectionError("connection reset"),
    ],
)
async def test_get_endpoint_connection_error_then_success(client, mock_session, error):
    """A transient connection failure is retried once."""
    mock_session.get.side_effect = [error, _acm(_ok([1]))]
    assert await client.get_endpoint("/test") == [1]
    assert mock_session.get.call_count == 2


async def test_get_endpoint_repeated_connection_error(client, mock_session):
    """Connection failures on both attempts become IOError."""
    mock_session.get.side_effect = aiohttp.ServerDisconnectedError()
    with pytest.raises(IOError, match="ServerDisconnectedError"):
        await client.get_endpoint("/test")
    assert mock_session.get.call_count == 2


async def test_get_endpoint_timeout_and_401_each_retry_once(
    client, mock_session, mock_auth
):
    """The transport retry and the 401 refresh retry are separate, single budgets."""
    mock_session.get.side_effect = [
        asyncio.TimeoutError(),
        _acm(AsyncMock(status=401)),
        _acm(_ok({"key": "value"})),
    ]
    assert await client.get_endpoint("/test") == {"key": "value"}
    assert mock_session.get.call_count == 3
    mock_auth.force_refresh.assert_awaited_once_with("fake-at")


async def test_get_endpoint_json_decode_error(client, mock_session):
    """Bad JSON becomes IOError."""
    response = AsyncMock(status=200)
    response.headers = {"Content-Type": "application/json"}
    response.json = AsyncMock(side_effect=json.JSONDecodeError("msg", "doc", 0))
    mock_session.get.return_value = _acm(response)
    with pytest.raises(IOError):
        await client.get_endpoint("/test")


async def test_get_endpoint_generic_exception(client, mock_session):
    """Generic transport failure becomes IOError."""
    mock_session.get.side_effect = Exception("A generic error occurred")
    with pytest.raises(IOError):
        await client.get_endpoint("/test")


async def test_get_endpoint_invalid_grant_maps_to_invalid_credentials(
    client, mock_auth
):
    """Auth0 InvalidGrant during AT mint surfaces as InvalidCredentialsException."""
    mock_auth.ensure_access_token = AsyncMock(
        side_effect=InvalidGrantError("rt revoked")
    )
    with pytest.raises(InvalidCredentialsException):
        await client.get_endpoint("/test")


async def test_get_device_data_success(client, mock_session):
    """Happy path: list -> details, only allowed device types kept."""
    apparatus_list = [
        {"apparatusId": 1, "name": "Generator 1", "type": ALLOWED_DEVICES[0]},
        {"apparatusId": 2, "name": "Generator 2", "type": DEVICE_TYPE_UNKNOWN},
    ]
    apparatus_detail = {"name": "Generator 1", "status": "Ready"}

    list_resp = AsyncMock(status=200)
    list_resp.headers = {"Content-Type": "application/json"}
    list_resp.json = AsyncMock(return_value=apparatus_list)

    detail_resp = AsyncMock(status=200)
    detail_resp.headers = {"Content-Type": "application/json"}
    detail_resp.json = AsyncMock(return_value=apparatus_detail)

    mock_session.get.side_effect = [_acm(list_resp), _acm(detail_resp)]

    result = await client.get_device_data()

    assert "1" in result
    assert result["1"].apparatus.name == "Generator 1"
    assert result["1"].apparatusDetail.name == "Generator 1"
    assert "2" not in result


async def test_get_device_data_no_apparatuses(client, mock_session):
    """Empty list -> empty dict."""
    resp = AsyncMock(status=200)
    resp.headers = {"Content-Type": "application/json"}
    resp.json = AsyncMock(return_value=[])
    mock_session.get.return_value = _acm(resp)
    result = await client.get_device_data()
    assert result == {}


async def test_get_device_data_apparatus_none(client, mock_session):
    """Decode failure on /Apparatus/list surfaces as IOError (poll failure)."""
    mock_session.get.return_value = _acm(AsyncMock(status=204))
    with pytest.raises(IOError, match="Failed to decode /Apparatus/list response"):
        await client.get_device_data()


async def test_get_device_data_apparatus_not_a_list(client, mock_session):
    """Unexpected dict instead of list surfaces as IOError (poll failure)."""
    resp = AsyncMock(status=200)
    resp.headers = {"Content-Type": "application/json"}
    resp.json = AsyncMock(return_value={"key": "value"})
    mock_session.get.return_value = _acm(resp)
    with pytest.raises(IOError, match="Expected list from /Apparatus/list"):
        await client.get_device_data()


async def test_get_device_data_no_detail(client, mock_session):
    """Apparatus list returns one device but details endpoint is 204."""
    apparatus_list = [
        {"apparatusId": 1, "name": "Generator 1", "type": ALLOWED_DEVICES[0]}
    ]
    list_resp = AsyncMock(status=200)
    list_resp.headers = {"Content-Type": "application/json"}
    list_resp.json = AsyncMock(return_value=apparatus_list)

    mock_session.get.side_effect = [_acm(list_resp), _acm(AsyncMock(status=204))]
    result = await client.get_device_data()
    assert result == {}


async def test_async_get_data_delegates_to_get_device_data(client, mock_session):
    """Top-level async_get_data returns the parsed device map with status history."""
    apparatus_list = [
        {"apparatusId": 1, "name": "Generator 1", "type": ALLOWED_DEVICES[0]}
    ]
    history_payload = {
        "apparatusId": 1,
        "statusHistory": [
            {
                "eventOccurred": "2026-12-30T14:08:23.533Z",
                "type": 1,
                "message": "Your generator is ready to run.",
                "eCode": 0,
                "eCodeLabel": None,
            }
        ],
    }
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Generator 1", "apparatusStatus": 1})),
        _acm(_ok(history_payload)),
    ]
    result = await client.async_get_data()
    assert list(result) == ["1"]
    assert result["1"].apparatusDetail.name == "Generator 1"
    assert result["1"].statusHistory is not None
    assert len(result["1"].statusHistory) == 1
    assert result["1"].statusHistory[0].message == "Your generator is ready to run."


async def test_get_device_data_skips_malformed_apparatus_entry(client, mock_session):
    """Malformed /Apparatus/list entries are skipped while valid siblings succeed."""
    apparatus_list = [
        {"apparatusId": "not-an-int", "name": "Broken", "type": ALLOWED_DEVICES[0]},
        {"apparatusId": 1, "name": "Generator 1", "type": ALLOWED_DEVICES[0]},
    ]
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Generator 1"})),
    ]
    result = await client.get_device_data()
    assert list(result) == ["1"]
    assert result["1"].apparatus.name == "Generator 1"


async def test_get_device_data_skips_malformed_detail_payload(client, mock_session):
    """Malformed /Apparatus/details payloads are skipped while valid siblings succeed."""
    apparatus_list = [
        {"apparatusId": 1, "name": "Bad Detail Gen", "type": ALLOWED_DEVICES[0]},
        {"apparatusId": 2, "name": "Good Gen", "type": ALLOWED_DEVICES[0]},
    ]
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"apparatusStatus": "not-an-int"})),
        _acm(_ok({"name": "Good Gen"})),
    ]
    result = await client.get_device_data()
    assert list(result) == ["2"]
    assert result["2"].apparatusDetail.name == "Good Gen"


async def test_get_endpoint_non_200_swallows_text_read_error(client, mock_session):
    """Errors reading a non-200 error body are swallowed before raising."""
    response = AsyncMock(status=502)
    response.text = AsyncMock(side_effect=RuntimeError("body stream failed"))
    mock_session.get.return_value = _acm(response)
    with pytest.raises(SessionExpiredException, match="status code 502"):
        await client.get_endpoint("/test")


async def test_get_status_history_parses_events(client, mock_session):
    """get_status_history calls statusHistory and skips malformed entries."""
    payload = {
        "apparatusId": 42,
        "statusHistory": [
            {
                "eventOccurred": "2026-12-30T14:08:23.533Z",
                "type": 1,
                "message": "Your generator is ready to run.",
                "eCode": 0,
                "eCodeLabel": None,
            },
            "not-a-dict",
            {"type": "bad-int"},
            {
                "eventOccurred": "2026-12-30T14:03:13.465Z",
                "type": 3,
                "message": "Exercising",
                "eCode": 0,
                "eCodeLabel": None,
            },
        ],
    }
    mock_session.get.return_value = _acm(_ok(payload))

    events = await client.get_status_history(42)

    assert events is not None
    assert [e.message for e in events] == [
        "Your generator is ready to run.",
        "Exercising",
    ]
    url = mock_session.get.call_args.args[0]
    assert url == (
        f"{API_BASE}/Apparatus/statusHistory/42"
        "?pageNumber=1&pageSize=5&acceptLanguage=en"
    )


async def test_get_status_history_handles_204_non_200_and_bad_payload(
    client, mock_session
):
    """204, non-200 HTTP errors, transport errors, and bad JSON return None."""
    mock_session.get.return_value = _acm(AsyncMock(status=204))
    assert await client.get_status_history(42) is None

    err_resp = AsyncMock(status=404)
    err_resp.text = AsyncMock(return_value="Not Found")
    mock_session.get.return_value = _acm(err_resp)
    assert await client.get_status_history(42) is None

    mock_session.get.side_effect = [
        _acm_raising(aiohttp.ClientConnectionError("reset")),
        _acm_raising(aiohttp.ClientConnectionError("reset")),
    ]
    assert await client.get_status_history(42) is None
    mock_session.get.side_effect = None

    mock_session.get.return_value = _acm(_ok(["unexpected-list"]))
    assert await client.get_status_history(42) is None

    mock_session.get.return_value = _acm(_ok({"statusHistory": "not-a-list"}))
    assert await client.get_status_history(42) is None


async def test_get_status_history_propagates_invalid_credentials(client, mock_auth):
    """Auth refresh failures still propagate as InvalidCredentialsException."""
    mock_auth.ensure_access_token = AsyncMock(side_effect=InvalidGrantError("revoked"))
    with pytest.raises(InvalidCredentialsException):
        await client.get_status_history(42)


async def test_get_status_history_handles_runtime_error_and_caps_page_size(
    client, mock_session, mock_auth
):
    """Auth0 5xx RuntimeError returns None; excess entries are capped to page_size."""
    mock_auth.ensure_access_token = AsyncMock(side_effect=RuntimeError("auth0 503"))
    assert await client.get_status_history(42) is None

    mock_auth.ensure_access_token = AsyncMock(return_value="fake-at")
    payload = {
        "apparatusId": 42,
        "statusHistory": [
            {"eventOccurred": f"2026-12-30T14:0{i}:00Z", "type": 1, "message": f"m{i}"}
            for i in range(10)
        ],
    }
    mock_session.get.return_value = _acm(_ok(payload))
    events = await client.get_status_history(42, page_size=5)
    assert events is not None
    assert len(events) == 5
    assert [e.message for e in events] == ["m0", "m1", "m2", "m3", "m4"]


async def test_async_get_data_throttles_status_history_and_refetches_on_change(
    client, mock_session, monkeypatch
):
    """Status history fetches on first poll, status/eCode change, or interval elapsed."""
    now = 1000.0
    monkeypatch.setattr(api_module.time, "monotonic", lambda: now)

    apparatus_list = [
        {"apparatusId": 1, "name": "Gen 1", "type": DEVICE_TYPE_GENERATOR},
        {"apparatusId": 2, "name": "Tank 1", "type": DEVICE_TYPE_PROPANE_MONITOR},
    ]
    hist_ready = {
        "apparatusId": 1,
        "statusHistory": [
            {
                "eventOccurred": "2026-12-30T14:08:23.533Z",
                "type": 1,
                "message": "Your generator is ready to run.",
                "eCode": 0,
                "eCodeLabel": None,
            }
        ],
    }
    hist_running = {
        "apparatusId": 1,
        "statusHistory": [
            {
                "eventOccurred": "2026-12-30T14:10:00.000Z",
                "type": 2,
                "message": "Running due to Utility Loss",
                "eCode": 0,
                "eCodeLabel": None,
            }
        ],
    }
    hist_fault = {
        "apparatusId": 1,
        "statusHistory": [
            {
                "eventOccurred": "2026-12-30T14:12:00.000Z",
                "type": 5,
                "message": "Overcrank",
                "eCode": 1100,
                "eCodeLabel": "1100",
            }
        ],
    }
    hist_later = {
        "apparatusId": 1,
        "statusHistory": [
            {
                "eventOccurred": "2026-12-30T14:27:00.000Z",
                "type": 1,
                "message": "Your generator is ready to run.",
                "eCode": 0,
                "eCodeLabel": None,
            }
        ],
    }

    # Poll 1: initial fetch calls statusHistory, maintenanceDetails, exercise, specifications & warranty for generator only.
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "apparatusStatus": 1, "eCodeLabel": None})),
        _acm(_ok({"name": "Tank 1"})),
        _acm(_ok(hist_ready)),
        _acm(AsyncMock(status=204)),
        _acm(AsyncMock(status=204)),
        _acm(AsyncMock(status=204)),
        _acm(AsyncMock(status=204)),
    ]
    res1 = await client.async_get_data()
    assert res1["1"].statusHistory[0].message == "Your generator is ready to run."
    assert res1["2"].statusHistory is None
    assert mock_session.get.call_count == 8

    # Poll 2 (2 min later, same status): statusHistory skipped, cached value reused.
    now += 120.0
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "apparatusStatus": 1, "eCodeLabel": None})),
        _acm(_ok({"name": "Tank 1"})),
    ]
    res2 = await client.async_get_data()
    assert res2["1"].statusHistory[0].message == "Your generator is ready to run."
    assert mock_session.get.call_count == 11

    # Poll 3 (2 min later, apparatusStatus changed): immediate refetch.
    now += 120.0
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "apparatusStatus": 2, "eCodeLabel": None})),
        _acm(_ok({"name": "Tank 1"})),
        _acm(_ok(hist_running)),
    ]
    res3 = await client.async_get_data()
    assert res3["1"].statusHistory[0].message == "Running due to Utility Loss"
    assert mock_session.get.call_count == 15

    # Poll 4 (2 min later, eCodeLabel changed): immediate refetch.
    now += 120.0
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "apparatusStatus": 2, "eCodeLabel": "1100"})),
        _acm(_ok({"name": "Tank 1"})),
        _acm(_ok(hist_fault)),
    ]
    res4 = await client.async_get_data()
    assert res4["1"].statusHistory[0].message == "Overcrank"
    assert mock_session.get.call_count == 19

    # Poll 5 (after STATUS_HISTORY_MIN_INTERVAL_SECONDS, same state): periodic refetch.
    now += STATUS_HISTORY_MIN_INTERVAL_SECONDS
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "apparatusStatus": 2, "eCodeLabel": "1100"})),
        _acm(_ok({"name": "Tank 1"})),
        _acm(_ok(hist_later)),
    ]
    res5 = await client.async_get_data()
    assert res5["1"].statusHistory[0].eventOccurred == "2026-12-30T14:27:00.000Z"
    assert mock_session.get.call_count == 23

    # Poll 6 (after interval, transient 204): keeps last cached history.
    now += STATUS_HISTORY_MIN_INTERVAL_SECONDS
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "apparatusStatus": 2, "eCodeLabel": "1100"})),
        _acm(_ok({"name": "Tank 1"})),
        _acm(AsyncMock(status=204)),
    ]
    res6 = await client.async_get_data()
    assert res6["1"].statusHistory[0].eventOccurred == "2026-12-30T14:27:00.000Z"

    # Poll 7 (generator removed from account): prunes stale cache entries.
    mock_session.get.side_effect = [
        _acm(_ok([apparatus_list[1]])),
        _acm(_ok({"name": "Tank 1"})),
    ]
    res7 = await client.async_get_data()
    assert list(res7) == ["2"]
    assert client._status_history_cache._entries == {}


async def test_attach_status_history_skips_generator_without_apparatus_id(client):
    """Generators missing apparatusId are skipped without calling the API."""
    item = Item(
        apparatus=Apparatus(apparatusId=None, type=DEVICE_TYPE_GENERATOR),
        apparatusDetail=ApparatusDetail(apparatusStatus=1),
    )
    await client._async_attach_status_history({"none": item})
    assert item.statusHistory is None
    assert client._status_history_cache._entries == {}


async def test_async_get_data_retries_transient_once_and_throttles_4xx(
    client, mock_session, mock_auth, monkeypatch
):
    """5xx retries once then throttles; 401/429 throttle immediately without RT rotation."""
    now = 2000.0
    monkeypatch.setattr(api_module.time, "monotonic", lambda: now)

    apparatus_list = [
        {"apparatusId": 1, "name": "Gen 1", "type": DEVICE_TYPE_GENERATOR}
    ]
    hist_ready = {
        "apparatusId": 1,
        "statusHistory": [
            {
                "eventOccurred": "2026-12-30T14:00:00Z",
                "type": 1,
                "message": "Your generator is ready to run.",
                "eCode": 0,
                "eCodeLabel": None,
            }
        ],
    }
    hist_fault = {
        "apparatusId": 1,
        "statusHistory": [
            {
                "eventOccurred": "2026-12-30T14:02:00Z",
                "type": 5,
                "message": "Overcrank",
                "eCode": 1100,
                "eCodeLabel": "1100",
            }
        ],
    }

    # Poll 1: initial READY history (+ 204 for maintenanceDetails, exercise, specifications, warranty).
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "apparatusStatus": 1, "eCodeLabel": None})),
        _acm(_ok(hist_ready)),
        _acm(AsyncMock(status=204)),
        _acm(AsyncMock(status=204)),
        _acm(AsyncMock(status=204)),
        _acm(AsyncMock(status=204)),
    ]
    res1 = await client.async_get_data()
    assert res1["1"].statusHistory[0].message == "Your generator is ready to run."

    # Poll 2 (2 min later, status -> FAULT): transient 502 keeps old state so Poll 3 retries.
    now += 120.0
    err_502 = AsyncMock(status=502)
    err_502.text = AsyncMock(return_value="Bad Gateway")
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "apparatusStatus": 5, "eCodeLabel": "1100"})),
        _acm(err_502),
    ]
    res2 = await client.async_get_data()
    assert res2["1"].statusHistory[0].message == "Your generator is ready to run."

    # Poll 3 (2 min later, still FAULT): retries once and succeeds.
    now += 120.0
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "apparatusStatus": 5, "eCodeLabel": "1100"})),
        _acm(_ok(hist_fault)),
    ]
    res3 = await client.async_get_data()
    assert res3["1"].statusHistory[0].message == "Overcrank"

    # Poll 4 & 5 (prolonged 503 outage on status -> READY): retries once, then throttles.
    now += 120.0
    err_503 = AsyncMock(status=503)
    err_503.text = AsyncMock(return_value="Unavailable")
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "apparatusStatus": 1, "eCodeLabel": None})),
        _acm(err_503),
    ]
    await client.async_get_data()
    now += 120.0
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "apparatusStatus": 1, "eCodeLabel": None})),
        _acm(err_503),
    ]
    await client.async_get_data()
    calls_after_retry = mock_session.get.call_count

    # Poll 6 (2 min later): throttled after 1 consecutive transient retry (no 3rd GET).
    now += 120.0
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "apparatusStatus": 1, "eCodeLabel": None})),
    ]
    await client.async_get_data()
    assert mock_session.get.call_count == calls_after_retry + 2

    # Poll 7 (after interval): endpoint-specific 401 throttles immediately without RT rotation.
    now += STATUS_HISTORY_MIN_INTERVAL_SECONDS
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "apparatusStatus": 1, "eCodeLabel": None})),
        _acm(AsyncMock(status=401)),
    ]
    await client.async_get_data()
    mock_auth.force_refresh.assert_not_awaited()
    calls_after_401 = mock_session.get.call_count

    # Poll 8 (2 min later): still throttled after 401 (no statusHistory GET).
    now += 120.0
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "apparatusStatus": 1, "eCodeLabel": None})),
    ]
    await client.async_get_data()
    assert mock_session.get.call_count == calls_after_401 + 2


async def test_get_maintenance_details_success_and_error_isolation(
    client, mock_session
):
    """get_maintenance_details parses schedule items and isolates 204/4xx/errors/malformed."""
    payload = {
        "maintenanceSchedule": [
            {
                "type": "Perform Schedule A items.",
                "date": "2028-11-03T00:00:00Z",
                "hours": "199",
            },
            "not-a-dict",
            {"type": 12345},  # wrong type triggers dacite error -> skipped
            {
                "type": "Inspect battery",
                "date": "2027-11-04T00:00:00Z",
                "hours": None,
            },
        ],
        "maintenanceHistory": [],
    }
    mock_session.get.return_value = _acm(_ok(payload))
    schedule = await client.get_maintenance_details(42)
    assert schedule is not None
    assert len(schedule) == 2
    assert schedule[0].type == "Perform Schedule A items."
    assert schedule[0].date == "2028-11-03T00:00:00Z"
    assert schedule[0].hours == "199"
    assert schedule[1].type == "Inspect battery"
    assert schedule[1].hours is None
    assert (
        mock_session.get.call_args.args[0]
        == f"{API_BASE}/Apparatus/maintenanceDetails/42?pageNumber=1&pageSize=3&acceptLanguage=en"
    )

    # HTTP 204 -> None
    mock_session.get.return_value = _acm(AsyncMock(status=204))
    assert await client.get_maintenance_details(42) is None

    # HTTP 403 and 404 -> None
    for status_code in (403, 404):
        err_resp = AsyncMock(status=status_code)
        err_resp.text = AsyncMock(return_value="Client Error")
        mock_session.get.return_value = _acm(err_resp)
        assert await client.get_maintenance_details(42) is None

    # Transport error -> None
    mock_session.get.side_effect = [
        _acm_raising(aiohttp.ClientConnectionError("boom")),
        _acm_raising(aiohttp.ClientConnectionError("boom")),
    ]
    assert await client.get_maintenance_details(42) is None
    mock_session.get.side_effect = None

    # Non-dict payload -> None
    mock_session.get.return_value = _acm(_ok(["unexpected"]))
    assert await client.get_maintenance_details(42) is None

    # Missing/non-list maintenanceSchedule -> None
    mock_session.get.return_value = _acm(_ok({"maintenanceSchedule": "invalid"}))
    assert await client.get_maintenance_details(42) is None


async def test_async_get_data_throttles_maintenance_details_and_refetches(
    client, mock_session, monkeypatch
):
    """Maintenance details throttle by interval, refetch on alert change or invalidation, and prune stale caches."""
    now = 3000.0
    monkeypatch.setattr(api_module.time, "monotonic", lambda: now)

    apparatus_list = [
        {"apparatusId": 1, "name": "Gen 1", "type": DEVICE_TYPE_GENERATOR},
        {"apparatusId": 2, "name": "Tank 1", "type": DEVICE_TYPE_PROPANE_MONITOR},
    ]
    sched_1 = {
        "maintenanceSchedule": [
            {
                "type": "Perform Schedule A items.",
                "date": "2028-11-03T00:00:00Z",
                "hours": "199",
            }
        ]
    }
    sched_2 = {
        "maintenanceSchedule": [
            {
                "type": "Perform Schedule A items.",
                "date": "2029-11-03T00:00:00Z",
                "hours": "200",
            }
        ]
    }
    sched_3 = {
        "maintenanceSchedule": [
            {
                "type": "Inspect battery",
                "date": "2027-11-04T00:00:00Z",
                "hours": None,
            }
        ]
    }

    # Poll 1: initial fetch calls maintenanceDetails for generator only.
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "hasMaintenanceAlert": False})),
        _acm(_ok({"name": "Tank 1"})),
        _acm(AsyncMock(status=204)),  # statusHistory
        _acm(_ok(sched_1)),  # maintenanceDetails
        _acm(AsyncMock(status=204)),  # exercise
        _acm(AsyncMock(status=204)),  # specifications
        _acm(AsyncMock(status=204)),  # warranty
    ]
    res1 = await client.async_get_data()
    assert res1["1"].maintenanceSchedule[0].hours == "199"
    assert res1["2"].maintenanceSchedule is None

    # Poll 2 (10 min later, same alert): maintenanceDetails skipped, cache reused.
    now += 600.0
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "hasMaintenanceAlert": False})),
        _acm(_ok({"name": "Tank 1"})),
    ]
    res2 = await client.async_get_data()
    assert res2["1"].maintenanceSchedule[0].hours == "199"

    # Poll 3 (hasMaintenanceAlert flipped to True): immediate refetch.
    now += 60.0
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "hasMaintenanceAlert": True})),
        _acm(_ok({"name": "Tank 1"})),
        _acm(_ok(sched_2)),
    ]
    res3 = await client.async_get_data()
    assert res3["1"].maintenanceSchedule[0].hours == "200"

    # Poll 4 (explicit invalidation): immediate refetch.
    client.invalidate_maintenance_details("1")
    now += 60.0
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "hasMaintenanceAlert": True})),
        _acm(_ok({"name": "Tank 1"})),
        _acm(_ok(sched_3)),
    ]
    res4 = await client.async_get_data()
    assert res4["1"].maintenanceSchedule[0].type == "Inspect battery"

    # Poll 5 (after MAINTENANCE_DETAILS_MIN_INTERVAL_SECONDS, 204): keeps cached schedule.
    now += MAINTENANCE_DETAILS_MIN_INTERVAL_SECONDS
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "hasMaintenanceAlert": True})),
        _acm(_ok({"name": "Tank 1"})),
        _acm(AsyncMock(status=204)),  # statusHistory
        _acm(AsyncMock(status=204)),  # maintenanceDetails
        _acm(AsyncMock(status=204)),  # exercise
    ]
    res5 = await client.async_get_data()
    assert res5["1"].maintenanceSchedule[0].type == "Inspect battery"

    # Poll 5b (after interval, empty schedule []): updates cache to empty list.
    now += MAINTENANCE_DETAILS_MIN_INTERVAL_SECONDS
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "hasMaintenanceAlert": True})),
        _acm(_ok({"name": "Tank 1"})),
        _acm(AsyncMock(status=204)),  # statusHistory
        _acm(_ok({"maintenanceSchedule": []})),  # maintenanceDetails
        _acm(AsyncMock(status=204)),  # exercise
    ]
    res5b = await client.async_get_data()
    assert res5b["1"].maintenanceSchedule == []

    # Poll 6 (generator removed): prunes stale maintenance cache entries.
    mock_session.get.side_effect = [
        _acm(_ok([apparatus_list[1]])),
        _acm(_ok({"name": "Tank 1"})),
    ]
    res6 = await client.async_get_data()
    assert list(res6) == ["2"]
    assert client._maintenance_cache._entries == {}


async def test_invalidate_maintenance_details_during_inflight_fetch(
    client, monkeypatch
):
    """Invalidating during an in-flight fetch prevents stale data from clobbering throttle."""
    now = 5000.0
    monkeypatch.setattr(api_module.time, "monotonic", lambda: now)

    stale_schedule = [
        api_module.MaintenanceScheduleItem(
            type="Perform Schedule A items.",
            date="2026-01-01T00:00:00Z",
            hours="0",
        )
    ]
    fresh_schedule = [
        api_module.MaintenanceScheduleItem(
            type="Perform Schedule A items.",
            date="2028-11-03T00:00:00Z",
            hours="200",
        )
    ]

    calls = 0

    async def fake_fetch(apparatus_id, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            # Simulate user pressing Clear Maintenance Alert while poll is in flight.
            client.invalidate_maintenance_details("1")
            return stale_schedule, True
        return fresh_schedule, True

    monkeypatch.setattr(client, "_get_maintenance_details_result", fake_fetch)

    item1 = Item(
        apparatus=Apparatus(apparatusId=1, type=DEVICE_TYPE_GENERATOR),
        apparatusDetail=ApparatusDetail(hasMaintenanceAlert=False),
    )
    await client._async_attach_maintenance_details({"1": item1})
    assert item1.maintenanceSchedule is None
    assert client._maintenance_cache.should_fetch("1", now, state=False) is True

    # Next poll immediately fetches fresh schedule (not throttled for 6 hours).
    item2 = Item(
        apparatus=Apparatus(apparatusId=1, type=DEVICE_TYPE_GENERATOR),
        apparatusDetail=ApparatusDetail(hasMaintenanceAlert=False),
    )
    await client._async_attach_maintenance_details({"1": item2})
    assert calls == 2
    assert item2.maintenanceSchedule == fresh_schedule


async def test_attach_maintenance_details_skips_generator_without_apparatus_id(client):
    """Generators missing apparatusId are skipped without calling the API."""
    item = Item(
        apparatus=Apparatus(apparatusId=None, type=DEVICE_TYPE_GENERATOR),
        apparatusDetail=ApparatusDetail(apparatusStatus=1),
    )
    await client._async_attach_maintenance_details({"none": item})
    assert item.maintenanceSchedule is None
    assert client._maintenance_cache._entries == {}


async def test_maintenance_details_transient_retry_and_4xx_throttling(
    client, mock_session, mock_auth, monkeypatch
):
    """5xx retries once then throttles; 401/403 throttle immediately without token refresh."""
    now = 4000.0
    monkeypatch.setattr(api_module.time, "monotonic", lambda: now)

    apparatus_list = [
        {"apparatusId": 1, "name": "Gen 1", "type": DEVICE_TYPE_GENERATOR}
    ]
    err_503 = AsyncMock(status=503)
    err_503.text = AsyncMock(return_value="Unavailable")

    # Poll 1: transient 503 on maintenanceDetails -> allows 1 retry on Poll 2.
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "hasMaintenanceAlert": False})),
        _acm(AsyncMock(status=204)),  # statusHistory
        _acm(err_503),  # maintenanceDetails
        _acm(AsyncMock(status=204)),  # exercise
        _acm(AsyncMock(status=204)),  # specifications
        _acm(AsyncMock(status=204)),  # warranty
    ]
    await client.async_get_data()

    # Poll 2: retries maintenanceDetails once -> still 503 -> throttles.
    now += 120.0
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "hasMaintenanceAlert": False})),
        _acm(err_503),
    ]
    await client.async_get_data()
    calls_after_retry = mock_session.get.call_count

    # Poll 3: throttled (no maintenanceDetails GET).
    now += 120.0
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "hasMaintenanceAlert": False})),
    ]
    await client.async_get_data()
    assert mock_session.get.call_count == calls_after_retry + 2

    # Poll 4 (after interval): 401 throttles immediately without refreshing token.
    now += MAINTENANCE_DETAILS_MIN_INTERVAL_SECONDS
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "hasMaintenanceAlert": False})),
        _acm(AsyncMock(status=204)),  # statusHistory
        _acm(AsyncMock(status=401)),  # maintenanceDetails
        _acm(AsyncMock(status=204)),  # exercise
    ]
    await client.async_get_data()
    mock_auth.force_refresh.assert_not_awaited()
    calls_after_401 = mock_session.get.call_count

    # Poll 5: still throttled after 401.
    now += 120.0
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "hasMaintenanceAlert": False})),
    ]
    await client.async_get_data()
    assert mock_session.get.call_count == calls_after_401 + 2


async def test_clear_maintenance_alert_and_delete_endpoint(
    client, mock_session, mock_auth
):
    """clear_maintenance_alert handles 200/204, 401 refresh, 4xx/5xx, and transport errors."""
    # 204 success
    mock_session.delete.return_value = _acm(AsyncMock(status=204))
    await client.clear_maintenance_alert(123)
    assert (
        mock_session.delete.call_args.args[0]
        == f"{API_BASE}/Apparatus/123/clearMaintenanceAlert"
    )
    assert mock_session.delete.call_args.kwargs["headers"]["Authorization"] == (
        "Bearer fake-at"
    )

    # 200 and 202 success
    for status_code in (200, 202):
        mock_session.delete.return_value = _acm(AsyncMock(status=status_code))
        await client.clear_maintenance_alert(123)

    # 401 -> force_refresh -> retry succeeds
    mock_auth.force_refresh = AsyncMock(return_value="refreshed-tok")
    mock_session.delete.side_effect = [
        _acm(AsyncMock(status=401)),
        _acm(AsyncMock(status=204)),
    ]
    await client.clear_maintenance_alert(123)
    mock_auth.force_refresh.assert_awaited_once_with("fake-at")
    assert mock_session.delete.call_args.kwargs["headers"]["Authorization"] == (
        "Bearer refreshed-tok"
    )

    # 401 after refresh -> SessionExpiredException
    mock_auth.force_refresh = AsyncMock(return_value="refreshed-tok")
    mock_session.delete.side_effect = [
        _acm(AsyncMock(status=401)),
        _acm(AsyncMock(status=401)),
    ]
    with pytest.raises(SessionExpiredException) as exc_info:
        await client.clear_maintenance_alert(123)
    assert exc_info.value.status_code == 401

    # 401 with allow_refresh=False -> SessionExpiredException without refresh
    mock_auth.force_refresh = AsyncMock()
    mock_session.delete.side_effect = [_acm(AsyncMock(status=401))]
    with pytest.raises(SessionExpiredException) as exc_info:
        await client.delete_endpoint(
            "/Apparatus/123/clearMaintenanceAlert", allow_refresh=False
        )
    assert exc_info.value.status_code == 401
    mock_auth.force_refresh.assert_not_awaited()

    # InvalidGrantError during force_refresh -> InvalidCredentialsException
    mock_auth.force_refresh = AsyncMock(side_effect=InvalidGrantError("expired"))
    mock_session.delete.side_effect = [_acm(AsyncMock(status=401))]
    with pytest.raises(InvalidCredentialsException):
        await client.clear_maintenance_alert(123)

    # InvalidGrantError during ensure_access_token -> InvalidCredentialsException
    mock_auth.ensure_access_token = AsyncMock(side_effect=InvalidGrantError("expired"))
    with pytest.raises(InvalidCredentialsException):
        await client.clear_maintenance_alert(123)
    mock_auth.ensure_access_token = AsyncMock(return_value="fake-at")

    # 403 with body text -> SessionExpiredException
    err_403 = AsyncMock(status=403)
    err_403.text = AsyncMock(return_value="Forbidden")
    mock_session.delete.side_effect = [_acm(err_403)]
    with pytest.raises(SessionExpiredException) as exc_info:
        await client.clear_maintenance_alert(123)
    assert exc_info.value.status_code == 403

    # 500 with unreadable body -> SessionExpiredException
    err_500 = AsyncMock(status=500)
    err_500.text = AsyncMock(side_effect=RuntimeError("bad decode"))
    mock_session.delete.side_effect = [_acm(err_500)]
    with pytest.raises(SessionExpiredException) as exc_info:
        await client.clear_maintenance_alert(123)
    assert exc_info.value.status_code == 500

    # Transport error -> GeneracApiError
    mock_session.delete.side_effect = [
        _acm_raising(aiohttp.ClientConnectionError("network down"))
    ]
    with pytest.raises(GeneracApiError, match="DELETE .* failed"):
        await client.clear_maintenance_alert(123)


async def test_get_specifications_success_and_error_isolation(client, mock_session):
    """get_specifications parses ApparatusInfo and isolates 204/4xx/errors/malformed."""
    payload = {
        "apparatusId": 42,
        "apparatusName": "Home Generator",
        "productType": "Air-Cooled",
        "description": "16KW GUARDIAN-NO T/SW AL",
        "properties": [
            {"name": "MAC Address", "value": "AA:BB:CC:DD:EE:FF", "type": "Device"},
            None,
            "not-a-dict",
            {"name": 12345},  # bad type -> skipped without dropping valid entries
            {"name": "Tags", "value": ["a", "b"], "type": "Meta"},
            {"name": "Serial Number", "value": "3001234567", "type": "General"},
        ],
        "attributes": [
            None,
            "not-a-dict",
            {"name": 12345},  # bad type -> skipped without dropping valid entries
            {"name": "Rated Output", "value": "16 kW", "type": 1},
        ],
    }
    mock_session.get.return_value = _acm(_ok(payload))
    specs = await client.get_specifications(42)
    assert specs is not None
    assert specs.productType == "Air-Cooled"
    assert specs.description == "16KW GUARDIAN-NO T/SW AL"
    assert len(specs.properties) == 3
    assert specs.properties[0].name == "MAC Address"
    assert specs.properties[1].value == ["a", "b"]
    assert len(specs.attributes) == 1
    assert specs.attributes[0].value == "16 kW"
    assert (
        mock_session.get.call_args.args[0] == f"{API_BASE}/Apparatus/specifications/42"
    )

    # HTTP 204 -> None
    mock_session.get.return_value = _acm(AsyncMock(status=204))
    assert await client.get_specifications(42) is None

    # HTTP 403 and 404 -> None
    for status_code in (403, 404):
        err_resp = AsyncMock(status=status_code)
        err_resp.text = AsyncMock(return_value="Client Error")
        mock_session.get.return_value = _acm(err_resp)
        assert await client.get_specifications(42) is None

    # Transport error -> None
    mock_session.get.side_effect = [
        _acm_raising(aiohttp.ClientConnectionError("boom")),
        _acm_raising(aiohttp.ClientConnectionError("boom")),
    ]
    assert await client.get_specifications(42) is None
    mock_session.get.side_effect = None

    # Non-dict payload -> None
    mock_session.get.return_value = _acm(_ok(["unexpected"]))
    assert await client.get_specifications(42) is None

    # Malformed field type triggers dacite error -> None
    mock_session.get.return_value = _acm(_ok({"apparatusId": "not-an-int"}))
    assert await client.get_specifications(42) is None


async def test_get_warranty_success_and_error_isolation(client, mock_session):
    """get_warranty parses ApparatusWarranty and isolates 204/4xx/errors/malformed."""
    payload = {
        "number": "11",
        "description": "3 Years Parts, 2 Years Labor, 2 Years Travel, 5 Years Engine & Alternator",
        "startDate": "2021-02-26T00:00:00",
        "expirationDate": "2026-02-25T00:00:00",
        "duration": "5 Years",
        "lastUpdated": "2026-12-29T13:59:19",
    }
    mock_session.get.return_value = _acm(_ok(payload))
    warranty = await client.get_warranty(42)
    assert warranty is not None
    assert warranty.number == "11"
    assert warranty.expirationDate == "2026-02-25T00:00:00"
    assert warranty.duration == "5 Years"
    assert mock_session.get.call_args.args[0] == f"{API_BASE}/Apparatus/42/warranty"

    # HTTP 204 -> None
    mock_session.get.return_value = _acm(AsyncMock(status=204))
    assert await client.get_warranty(42) is None

    # HTTP 403 and 404 -> None
    for status_code in (403, 404):
        err_resp = AsyncMock(status=status_code)
        err_resp.text = AsyncMock(return_value="Client Error")
        mock_session.get.return_value = _acm(err_resp)
        assert await client.get_warranty(42) is None

    # Transport error -> None
    mock_session.get.side_effect = [
        _acm_raising(aiohttp.ClientConnectionError("boom")),
        _acm_raising(aiohttp.ClientConnectionError("boom")),
    ]
    assert await client.get_warranty(42) is None
    mock_session.get.side_effect = None

    # Non-dict payload -> None
    mock_session.get.return_value = _acm(_ok(["unexpected"]))
    assert await client.get_warranty(42) is None

    # Malformed field type triggers dacite error -> None
    mock_session.get.return_value = _acm(_ok({"description": 12345}))
    assert await client.get_warranty(42) is None


async def test_async_get_data_specs_and_warranty_independent_caching_and_throttling(
    client, mock_session, mock_auth, monkeypatch
):
    """Specifications and warranty are cached/throttled independently on a 24h cadence."""
    now = 10000.0
    monkeypatch.setattr(api_module.time, "monotonic", lambda: now)

    apparatus_list = [
        {"apparatusId": 1, "name": "Gen 1", "type": DEVICE_TYPE_GENERATOR},
        {"apparatusId": 2, "name": "Tank 1", "type": DEVICE_TYPE_PROPANE_MONITOR},
    ]
    specs_v1 = {
        "description": "16KW GUARDIAN",
        "attributes": [{"name": "Rated Output", "value": "16 kW", "type": 1}],
    }
    specs_v2 = {
        "description": "22KW GUARDIAN",
        "attributes": [{"name": "Rated Output", "value": "22 kW", "type": 1}],
    }
    warranty_v1 = {
        "description": "5 Year Limited",
        "startDate": "2021-02-26T00:00:00",
        "expirationDate": "2026-02-25T00:00:00",
        "duration": "5 Years",
    }
    err_404 = AsyncMock(status=404)
    err_404.text = AsyncMock(return_value="Not Found")
    err_503 = AsyncMock(status=503)
    err_503.text = AsyncMock(return_value="Unavailable")

    # Poll 1: specs succeeds (200), warranty fails with 404 (throttled independently).
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1"})),
        _acm(_ok({"name": "Tank 1"})),
        _acm(AsyncMock(status=204)),  # statusHistory
        _acm(AsyncMock(status=204)),  # maintenanceDetails
        _acm(AsyncMock(status=204)),  # exercise
        _acm(_ok(specs_v1)),  # specifications
        _acm(err_404),  # warranty
    ]
    res1 = await client.async_get_data()
    assert res1["1"].specifications.description == "16KW GUARDIAN"
    assert res1["1"].warranty is None
    assert res1["2"].specifications is None
    assert res1["2"].warranty is None

    # Poll 2 (1 hour later): both specs and warranty are throttled; cached specs reused.
    now += 3600.0
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1"})),
        _acm(_ok({"name": "Tank 1"})),
        _acm(AsyncMock(status=204)),  # statusHistory
    ]
    res2 = await client.async_get_data()
    assert res2["1"].specifications.description == "16KW GUARDIAN"
    assert res2["1"].warranty is None

    # Poll 3 (after 24 hours): specs returns 503 (retries once), warranty succeeds (200).
    now += max(SPECIFICATIONS_MIN_INTERVAL_SECONDS, WARRANTY_MIN_INTERVAL_SECONDS)
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1"})),
        _acm(_ok({"name": "Tank 1"})),
        _acm(AsyncMock(status=204)),  # statusHistory
        _acm(AsyncMock(status=204)),  # maintenanceDetails
        _acm(AsyncMock(status=204)),  # exercise
        _acm(err_503),  # specifications (transient -> retries once)
        _acm(_ok(warranty_v1)),  # warranty
    ]
    res3 = await client.async_get_data()
    assert res3["1"].specifications.description == "16KW GUARDIAN"
    assert res3["1"].warranty.expirationDate == "2026-02-25T00:00:00"

    # Poll 4 (2 min later): specs retries once and succeeds; warranty stays throttled.
    now += 120.0
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1"})),
        _acm(_ok({"name": "Tank 1"})),
        _acm(_ok(specs_v2)),  # specifications retry
    ]
    res4 = await client.async_get_data()
    assert res4["1"].specifications.description == "22KW GUARDIAN"
    assert res4["1"].warranty.expirationDate == "2026-02-25T00:00:00"

    # Poll 5 (after 24 hours): 401 on warranty throttles without token refresh; 204 keeps cached specs.
    now += max(SPECIFICATIONS_MIN_INTERVAL_SECONDS, WARRANTY_MIN_INTERVAL_SECONDS)
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1"})),
        _acm(_ok({"name": "Tank 1"})),
        _acm(AsyncMock(status=204)),  # statusHistory
        _acm(AsyncMock(status=204)),  # maintenanceDetails
        _acm(AsyncMock(status=204)),  # exercise
        _acm(AsyncMock(status=204)),  # specifications
        _acm(AsyncMock(status=401)),  # warranty
    ]
    res5 = await client.async_get_data()
    mock_auth.force_refresh.assert_not_awaited()
    assert res5["1"].specifications.description == "22KW GUARDIAN"
    assert res5["1"].warranty.expirationDate == "2026-02-25T00:00:00"

    # Poll 6 (generator removed): prunes specs & warranty caches.
    mock_session.get.side_effect = [
        _acm(_ok([apparatus_list[1]])),
        _acm(_ok({"name": "Tank 1"})),
    ]
    res6 = await client.async_get_data()
    assert list(res6) == ["2"]
    assert client._specifications_cache._entries == {}
    assert client._warranty_cache._entries == {}


async def test_attach_specs_and_warranty_skip_generator_without_apparatus_id(client):
    """Generators missing apparatusId are skipped for specifications and warranty."""
    item = Item(
        apparatus=Apparatus(apparatusId=None, type=DEVICE_TYPE_GENERATOR),
        apparatusDetail=ApparatusDetail(apparatusStatus=1),
    )
    await client._async_attach_specifications({"none": item})
    await client._async_attach_warranty({"none": item})
    assert item.specifications is None
    assert item.warranty is None
    assert client._specifications_cache._entries == {}
    assert client._warranty_cache._entries == {}


async def test_status_history_cache_retries_408_copies_and_accepts_empty_list(
    client, mock_session, monkeypatch
):
    """HTTP 408 retries once before throttling; cached lists are copied; [] updates cache."""
    now = 3000.0
    monkeypatch.setattr(api_module.time, "monotonic", lambda: now)

    apparatus_list = [
        {"apparatusId": 1, "name": "Gen 1", "type": DEVICE_TYPE_GENERATOR}
    ]
    err_408 = AsyncMock(status=408)
    err_408.text = AsyncMock(return_value="Request Timeout")

    # Poll 1: initial HTTP 408 does not throttle, so Poll 2 retries
    # (+ 204 for maintenanceDetails, exercise, specifications, and warranty so they throttle).
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "apparatusStatus": 1, "eCodeLabel": None})),
        _acm(err_408),
        _acm(AsyncMock(status=204)),
        _acm(AsyncMock(status=204)),
        _acm(AsyncMock(status=204)),
        _acm(AsyncMock(status=204)),
    ]
    res1 = await client.async_get_data()
    assert res1["1"].statusHistory is None

    # Poll 2 (2 min later): retries and succeeds.
    now += 120.0
    hist = {
        "apparatusId": 1,
        "statusHistory": [
            {
                "eventOccurred": "2026-12-30T14:00:00Z",
                "type": 1,
                "message": "Ready",
                "eCode": 0,
                "eCodeLabel": None,
            }
        ],
    }
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "apparatusStatus": 1, "eCodeLabel": None})),
        _acm(_ok(hist)),
    ]
    res2 = await client.async_get_data()
    assert res2["1"].statusHistory is not None
    assert len(res2["1"].statusHistory) == 1
    # Mutating the returned list must not mutate the cache.
    res2["1"].statusHistory.clear()

    # Poll 3 (2 min later): throttled, returns intact shallow copy.
    now += 120.0
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "apparatusStatus": 1, "eCodeLabel": None})),
    ]
    res3 = await client.async_get_data()
    assert res3["1"].statusHistory is not None
    assert [e.message for e in res3["1"].statusHistory] == ["Ready"]

    # Poll 4 (after interval): empty list replaces prior cached events.
    now += STATUS_HISTORY_MIN_INTERVAL_SECONDS
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "apparatusStatus": 1, "eCodeLabel": None})),
        _acm(_ok({"apparatusId": 1, "statusHistory": []})),
    ]
    res4 = await client.async_get_data()
    assert res4["1"].statusHistory == []

    # Poll 5 & 6 (after interval): two consecutive 408s retry once, then throttle.
    now += STATUS_HISTORY_MIN_INTERVAL_SECONDS
    calls_before_408 = mock_session.get.call_count
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "apparatusStatus": 1, "eCodeLabel": None})),
        _acm(err_408),
    ]
    res5 = await client.async_get_data()
    assert res5["1"].statusHistory == []
    assert mock_session.get.call_count == calls_before_408 + 3

    now += 120.0
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "apparatusStatus": 1, "eCodeLabel": None})),
        _acm(err_408),
    ]
    res6 = await client.async_get_data()
    assert res6["1"].statusHistory == []
    calls_after_second_408 = mock_session.get.call_count
    assert calls_after_second_408 == calls_before_408 + 6

    now += 120.0
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "apparatusStatus": 1, "eCodeLabel": None})),
    ]
    res7 = await client.async_get_data()
    assert res7["1"].statusHistory == []
    assert mock_session.get.call_count == calls_after_second_408 + 2


async def test_get_exercise_schedule_success_and_error_isolation(
    client, mock_session, mock_auth
):
    """get_exercise_schedule parses valid payloads and isolates 204/4xx/5xx/malformed errors."""
    payload = {
        "apparatusId": 123456,
        "apparatusName": "Generator",
        "apparatusPanelId": "21",
        "apparatusStatus": 1,
        "isConnected": True,
        "scheduleIsSet": True,
        "interval": 0,
        "day": 1,
        "timeUtc": "11:00:00",
        "timeZoneOffset": None,
        "statusLabel": "Ready to run",
        "duration": None,
        "lowSpeedEnabled": None,
        "smartExerciseEnabled": None,
        "transferInterval": None,
    }
    mock_session.get.return_value = _acm(_ok(payload))
    schedule = await client.get_exercise_schedule(123456)
    assert schedule is not None
    assert schedule.scheduleIsSet is True
    assert schedule.interval == 0
    assert schedule.day == 1
    assert schedule.timeUtc == "11:00:00"
    assert mock_session.get.call_args.args[0] == f"{API_BASE}/Apparatus/exercise/123456"

    # HTTP 204 -> None, throttled
    mock_session.get.return_value = _acm(AsyncMock(status=204))
    res, should_throttle = await client._get_exercise_schedule_result(123456)
    assert res is None
    assert should_throttle is True

    # Non-dict JSON -> None, throttled
    mock_session.get.return_value = _acm(_ok(["unexpected"]))
    res, should_throttle = await client._get_exercise_schedule_result(123456)
    assert res is None
    assert should_throttle is True

    # Dict with no valid schedule values (even with apparatusId) -> None, throttled
    for stub in (
        {"error": "unsupported"},
        {"apparatusId": 123456, "error": "temporarily unavailable"},
        {"apparatusId": 123456, "scheduleIsSet": None, "interval": None},
        {"scheduleIsSet": "true", "interval": "weekly"},
    ):
        mock_session.get.return_value = _acm(_ok(stub))
        res, should_throttle = await client._get_exercise_schedule_result(123456)
        assert res is None, stub
        assert should_throttle is True

    # Legitimate unset schedule (scheduleIsSet=False) is preserved
    mock_session.get.return_value = _acm(
        _ok({"apparatusId": 123456, "scheduleIsSet": False})
    )
    res, should_throttle = await client._get_exercise_schedule_result(123456)
    assert should_throttle is True
    assert res is not None
    assert res.scheduleIsSet is False

    # Partial/mismatched field types degrade only those fields instead of dropping the schedule
    mock_session.get.return_value = _acm(
        _ok(
            {
                "apparatusId": 123456,
                "apparatusPanelId": 23,
                "apparatusStatus": "Ready",
                "isConnected": 1,
                "scheduleIsSet": True,
                "interval": 1,
                "day": 3,
                "timeUtc": "14:00:00",
                "timeZoneOffset": -5,
                "duration": 12.5,
                "lowSpeedEnabled": False,
                "smartExerciseEnabled": True,
                "transferInterval": 2,
            }
        )
    )
    res, should_throttle = await client._get_exercise_schedule_result(123456)
    assert should_throttle is True
    assert res is not None
    assert res.apparatusPanelId == 23
    assert res.apparatusStatus is None
    assert res.isConnected is None
    assert res.interval == 1
    assert res.timeZoneOffset == -5
    assert res.duration == 12.5
    assert res.lowSpeedEnabled is False
    assert res.smartExerciseEnabled is True
    assert res.transferInterval == 2

    # String scalar and non-finite float filtering in _opt_scalar
    mock_session.get.return_value = _acm(
        _ok(
            {
                "scheduleIsSet": True,
                "timeZoneOffset": "-05:00",
                "duration": float("nan"),
            }
        )
    )
    res, should_throttle = await client._get_exercise_schedule_result(123456)
    assert should_throttle is True
    assert res is not None
    assert res.timeZoneOffset == "-05:00"
    assert res.duration is None

    # HTTP 403 -> None, throttled immediately without token refresh
    err_403 = AsyncMock(status=403)
    err_403.text = AsyncMock(return_value="Forbidden")
    mock_session.get.return_value = _acm(err_403)
    res, should_throttle = await client._get_exercise_schedule_result(
        123456, allow_refresh=False
    )
    assert res is None
    assert should_throttle is True
    mock_auth.force_refresh.assert_not_awaited()

    # HTTP 503 -> None, transient (retry allowed)
    err_503 = AsyncMock(status=503)
    err_503.text = AsyncMock(return_value="Unavailable")
    mock_session.get.return_value = _acm(err_503)
    res, should_throttle = await client._get_exercise_schedule_result(
        123456, allow_refresh=False
    )
    assert res is None
    assert should_throttle is False

    # Transport OSError -> None, transient (retry allowed)
    mock_session.get.side_effect = OSError("connection reset")
    res, should_throttle = await client._get_exercise_schedule_result(
        123456, allow_refresh=False
    )
    assert res is None
    assert should_throttle is False


async def test_async_get_data_exercise_schedule_caching_invalidation_and_pruning(
    client, mock_session, mock_auth, monkeypatch
):
    """Exercise schedule is cached on a 6h cadence, invalidated on demand, and pruned."""
    now = 20000.0
    monkeypatch.setattr(api_module.time, "monotonic", lambda: now)

    apparatus_list = [
        {"apparatusId": 1, "name": "Gen 1", "type": DEVICE_TYPE_GENERATOR},
        {"apparatusId": 2, "name": "Tank 1", "type": DEVICE_TYPE_PROPANE_MONITOR},
    ]
    sched_v1 = {
        "apparatusId": 1,
        "scheduleIsSet": True,
        "interval": 0,
        "day": 1,
        "timeUtc": "11:00:00",
    }
    sched_v2 = {
        "apparatusId": 1,
        "scheduleIsSet": True,
        "interval": 1,
        "day": 3,
        "timeUtc": "15:00:00",
        "smartExerciseEnabled": True,
        "transferInterval": 2,
    }

    # Poll 1: initial fetch attaches exerciseSchedule for generator only.
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1"})),
        _acm(_ok({"name": "Tank 1"})),
        _acm(AsyncMock(status=204)),  # statusHistory
        _acm(AsyncMock(status=204)),  # maintenanceDetails
        _acm(_ok(sched_v1)),  # exercise
        _acm(AsyncMock(status=204)),  # specifications
        _acm(AsyncMock(status=204)),  # warranty
    ]
    res1 = await client.async_get_data()
    assert res1["1"].exerciseSchedule is not None
    assert res1["1"].exerciseSchedule.interval == 0
    assert res1["2"].exerciseSchedule is None

    # Poll 2 (10 min later): exercise endpoint skipped, cached schedule reused.
    now += 600.0
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1"})),
        _acm(_ok({"name": "Tank 1"})),
    ]
    res2 = await client.async_get_data()
    assert res2["1"].exerciseSchedule.interval == 0

    # Poll 3 (explicit invalidation): immediate refetch.
    client.invalidate_exercise_schedule("1")
    now += 60.0
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1"})),
        _acm(_ok({"name": "Tank 1"})),
        _acm(_ok(sched_v2)),  # exercise
    ]
    res3 = await client.async_get_data()
    assert res3["1"].exerciseSchedule.interval == 1
    assert res3["1"].exerciseSchedule.smartExerciseEnabled is True
    assert res3["1"].exerciseSchedule.transferInterval == 2

    # Poll 4 (after 6 hours, 401): throttles without refreshing token and keeps cached value.
    now += EXERCISE_SCHEDULE_MIN_INTERVAL_SECONDS
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1"})),
        _acm(_ok({"name": "Tank 1"})),
        _acm(AsyncMock(status=204)),  # statusHistory
        _acm(AsyncMock(status=204)),  # maintenanceDetails
        _acm(AsyncMock(status=401)),  # exercise
    ]
    res4 = await client.async_get_data()
    mock_auth.force_refresh.assert_not_awaited()
    assert res4["1"].exerciseSchedule.interval == 1
    calls_after_401 = mock_session.get.call_count

    # Poll 4b (2 min later): exercise endpoint stays throttled after 401.
    now += 120.0
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1"})),
        _acm(_ok({"name": "Tank 1"})),
    ]
    res4b = await client.async_get_data()
    assert res4b["1"].exerciseSchedule.interval == 1
    assert mock_session.get.call_count == calls_after_401 + 3

    # Poll 5 (generator removed): prunes stale exercise cache entry.
    mock_session.get.side_effect = [
        _acm(_ok([apparatus_list[1]])),
        _acm(_ok({"name": "Tank 1"})),
    ]
    res5 = await client.async_get_data()
    assert list(res5) == ["2"]
    assert client._exercise_schedule_cache._entries == {}


async def test_attach_exercise_schedule_skips_generator_without_apparatus_id(client):
    """Generators missing apparatusId are skipped without calling the API."""
    item = Item(
        apparatus=Apparatus(apparatusId=None, type=DEVICE_TYPE_GENERATOR),
        apparatusDetail=ApparatusDetail(apparatusStatus=1),
    )
    await client._async_attach_exercise_schedule({"none": item})
    assert item.exerciseSchedule is None
    assert client._exercise_schedule_cache._entries == {}

"""Tests for Generac API Client."""
import asyncio
import json
from unittest.mock import AsyncMock
from unittest.mock import MagicMock

import aiohttp
import pytest
from custom_components.generac import api as api_module
from custom_components.generac.api import GeneracApiClient
from custom_components.generac.api import InvalidCredentialsException
from custom_components.generac.api import SessionExpiredException
from custom_components.generac.auth import InvalidGrantError
from custom_components.generac.auth import REQUEST_TIMEOUT
from custom_components.generac.const import ALLOWED_DEVICES
from custom_components.generac.const import API_BASE
from custom_components.generac.const import DEVICE_TYPE_GENERATOR
from custom_components.generac.const import DEVICE_TYPE_PROPANE_MONITOR
from custom_components.generac.const import DEVICE_TYPE_UNKNOWN
from custom_components.generac.const import STATUS_HISTORY_MIN_INTERVAL_SECONDS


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

    # Poll 1: initial fetch calls statusHistory for generator only (not propane).
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "apparatusStatus": 1, "eCodeLabel": None})),
        _acm(_ok({"name": "Tank 1"})),
        _acm(_ok(hist_ready)),
    ]
    res1 = await client.async_get_data()
    assert res1["1"].statusHistory[0].message == "Your generator is ready to run."
    assert res1["2"].statusHistory is None
    assert mock_session.get.call_count == 4

    # Poll 2 (2 min later, same status): statusHistory skipped, cached value reused.
    now += 120.0
    mock_session.get.side_effect = [
        _acm(_ok(apparatus_list)),
        _acm(_ok({"name": "Gen 1", "apparatusStatus": 1, "eCodeLabel": None})),
        _acm(_ok({"name": "Tank 1"})),
    ]
    res2 = await client.async_get_data()
    assert res2["1"].statusHistory[0].message == "Your generator is ready to run."
    assert mock_session.get.call_count == 7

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
    assert mock_session.get.call_count == 11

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
    assert mock_session.get.call_count == 15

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
    assert mock_session.get.call_count == 19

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

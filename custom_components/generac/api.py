"""Generac MobileLink API client.

The API itself is plain HTTPS + Bearer auth — no DPoP at this layer.
The Bearer token comes from `GeneracAuth`, which mints fresh access
tokens by exercising a DPoP-bound refresh_token against Auth0.

API versioning: `/api/v1`, `/api/v2`, `/api/v5`, and `/api/v6` return
identical payloads for the endpoints we use. The current Mobile Link app
uses `/api/v6`; we follow suit for futureproofing.
"""
import asyncio
import json
import logging
import time

import aiohttp
from dacite import from_dict

from .auth import GeneracAuth
from .auth import InvalidGrantError
from .auth import REQUEST_TIMEOUT
from .auth import USER_AGENT_API
from .const import ALLOWED_DEVICES
from .const import API_BASE
from .const import DEVICE_TYPE_GENERATOR
from .const import STATUS_HISTORY_MIN_INTERVAL_SECONDS
from .models import Apparatus
from .models import ApparatusDetail
from .models import Item
from .models import StatusHistoryEvent

REQUEST_RETRY_DELAY = 1

_LOGGER: logging.Logger = logging.getLogger(__package__)


class InvalidCredentialsException(Exception):
    """Credentials supplied by the user were rejected."""


class SessionExpiredException(Exception):
    """The current access token / refresh token is no longer valid."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class GeneracApiClient:
    """HTTP client for the MobileLink API.

    The client owns the lifetime of the underlying auth handle's access
    token but does NOT persist anything; persistence happens at the
    ConfigEntry layer in `__init__.py`.
    """

    def __init__(
        self,
        session: aiohttp.ClientSession,
        auth: GeneracAuth,
    ) -> None:
        self._session = session
        self._auth = auth
        self._status_history_cache: dict[str, list[StatusHistoryEvent]] = {}
        self._status_history_last_fetch: dict[str, float] = {}
        self._status_history_last_state: dict[str, tuple[int | None, str | None]] = {}
        self._status_history_transient_retried: set[str] = set()

    async def async_get_data(self) -> dict[str, Item] | None:
        """Top-level entry point used by the coordinator."""
        data = await self.get_device_data()
        if isinstance(data, dict):
            await self._async_attach_status_history(data)
        return data

    async def _async_attach_status_history(self, data: dict[str, Item]) -> None:
        """Fetch and attach throttled status history for generators.

        Fetches on the first poll, immediately whenever a generator's status or
        error code changes, and otherwise at most once per
        `STATUS_HISTORY_MIN_INTERVAL_SECONDS` so fast active/boost polling does
        not hammer the history endpoint.
        """
        active_ids = set(data)
        for stale_id in list(self._status_history_cache):
            if stale_id not in active_ids:
                self._status_history_cache.pop(stale_id, None)
        for stale_id in list(self._status_history_last_fetch):
            if stale_id not in active_ids:
                self._status_history_last_fetch.pop(stale_id, None)
        for stale_id in list(self._status_history_last_state):
            if stale_id not in active_ids:
                self._status_history_last_state.pop(stale_id, None)
        self._status_history_transient_retried.intersection_update(active_ids)

        now = time.monotonic()
        for device_id, item in data.items():
            if item.apparatus.type != DEVICE_TYPE_GENERATOR:
                continue
            if item.apparatus.apparatusId is None:
                continue

            current_state = (
                item.apparatusDetail.apparatusStatus,
                item.apparatusDetail.eCodeLabel,
            )
            last_fetch = self._status_history_last_fetch.get(device_id)
            state_changed = (
                device_id in self._status_history_last_state
                and self._status_history_last_state[device_id] != current_state
            )
            interval_elapsed = (
                last_fetch is None
                or (now - last_fetch) >= STATUS_HISTORY_MIN_INTERVAL_SECONDS
            )

            if state_changed or interval_elapsed:
                events, should_throttle = await self._get_status_history_result(
                    item.apparatus.apparatusId,
                    allow_refresh=False,
                )
                if should_throttle:
                    self._status_history_transient_retried.discard(device_id)
                    self._status_history_last_fetch[device_id] = now
                    self._status_history_last_state[device_id] = current_state
                elif device_id in self._status_history_transient_retried:
                    self._status_history_transient_retried.discard(device_id)
                    self._status_history_last_fetch[device_id] = now
                    self._status_history_last_state[device_id] = current_state
                else:
                    self._status_history_transient_retried.add(device_id)
                if events is not None:
                    self._status_history_cache[device_id] = events

            if device_id in self._status_history_cache:
                item.statusHistory = list(self._status_history_cache[device_id])

    async def get_device_data(self) -> dict[str, Item] | None:
        apparatuses = await self.get_endpoint("/Apparatus/list")
        if apparatuses is None:
            # Decode failure on /Apparatus/list — surface as a poll
            # failure rather than treating it as "fleet has zero devices".
            raise IOError("Failed to decode /Apparatus/list response")
        if not isinstance(apparatuses, list):
            raise IOError(
                f"Expected list from /Apparatus/list, got {type(apparatuses).__name__}: "
                f"{str(apparatuses)[:200]}"
            )

        data: dict[str, Item] = {}
        for raw in apparatuses:
            try:
                apparatus = from_dict(Apparatus, raw)
            except Exception as ex:
                _LOGGER.warning(
                    "Skipping malformed apparatus entry: %s (raw=%s)",
                    ex,
                    str(raw)[:200],
                )
                continue
            if apparatus.type not in ALLOWED_DEVICES:
                _LOGGER.debug(
                    "Unknown apparatus type %s %s", apparatus.type, apparatus.name
                )
                continue

            detail_json = await self.get_endpoint(
                f"/Apparatus/details/{apparatus.apparatusId}"
            )
            if detail_json is None:
                _LOGGER.debug(
                    "Could not decode response from /Apparatus/details/%s",
                    apparatus.apparatusId,
                )
                continue
            try:
                detail = from_dict(ApparatusDetail, detail_json)
            except Exception as ex:
                _LOGGER.warning(
                    "Skipping apparatus %s due to malformed detail payload: %s",
                    apparatus.apparatusId,
                    ex,
                )
                continue
            data[str(apparatus.apparatusId)] = Item(apparatus, detail)
        return data

    async def get_status_history(
        self,
        apparatus_id: int,
        *,
        page_number: int = 1,
        page_size: int = 5,
        accept_language: str = "en",
    ) -> list[StatusHistoryEvent] | None:
        """Fetch recent status history entries for a generator.

        Returns `None` when the endpoint returns HTTP 204, an unsupported/non-200
        status, a transient error, or a malformed payload so unsupported
        controllers do not break normal device polling.
        """
        events, _ = await self._get_status_history_result(
            apparatus_id,
            page_number=page_number,
            page_size=page_size,
            accept_language=accept_language,
        )
        return events

    async def _get_status_history_result(
        self,
        apparatus_id: int,
        *,
        page_number: int = 1,
        page_size: int = 5,
        accept_language: str = "en",
        allow_refresh: bool = True,
    ) -> tuple[list[StatusHistoryEvent] | None, bool]:
        """Fetch status history and return `(events, should_throttle)`.

        `should_throttle` is `True` for HTTP 200/204 and malformed responses
        (so unsupported controllers are not polled aggressively), and `False`
        for transient transport/HTTP/auth-refresh errors so state transitions
        retry on the next poll.
        """
        endpoint = (
            f"/Apparatus/statusHistory/{apparatus_id}"
            f"?pageNumber={page_number}&pageSize={page_size}"
            f"&acceptLanguage={accept_language}"
        )
        try:
            payload = await self.get_endpoint(endpoint, allow_refresh=allow_refresh)
        except SessionExpiredException as ex:
            _LOGGER.warning(
                "Status history unavailable for apparatus %s: %s",
                apparatus_id,
                ex,
            )
            is_client_error = ex.status_code is not None and 400 <= ex.status_code < 500
            return None, is_client_error
        except (OSError, RuntimeError) as ex:
            _LOGGER.warning(
                "Status history unavailable for apparatus %s: %s",
                apparatus_id,
                ex,
            )
            return None, False

        if payload is None:
            return None, True
        if not isinstance(payload, dict):
            _LOGGER.warning(
                "Unexpected statusHistory payload for apparatus %s: %s",
                apparatus_id,
                type(payload).__name__,
            )
            return None, True

        raw_events = payload.get("statusHistory")
        if not isinstance(raw_events, list):
            _LOGGER.warning(
                "Missing or invalid statusHistory list for apparatus %s",
                apparatus_id,
            )
            return None, True

        limit = max(0, page_size)
        events: list[StatusHistoryEvent] = []
        for raw_event in raw_events:
            if len(events) >= limit:
                break
            if not isinstance(raw_event, dict):
                continue
            try:
                events.append(from_dict(StatusHistoryEvent, raw_event))
            except Exception as ex:
                _LOGGER.warning(
                    "Skipping malformed statusHistory entry for apparatus %s: %s",
                    apparatus_id,
                    ex,
                )
        return events, True

    async def get_endpoint(self, endpoint: str, *, allow_refresh: bool = True):
        try:
            access_token = await self._auth.ensure_access_token()
        except InvalidGrantError as ex:
            raise InvalidCredentialsException(str(ex)) from ex

        url = API_BASE + endpoint
        refreshed = False
        retried = False
        while True:
            try:
                status, data = await self._get(url, access_token)
            except (asyncio.TimeoutError, aiohttp.ClientConnectionError) as ex:
                # GET is idempotent: retry a transient transport failure once.
                if retried:
                    raise IOError(
                        f"GET {url} failed after retry: {type(ex).__name__}: {ex}"
                    ) from ex
                retried = True
                _LOGGER.warning(
                    "Mobile Link request for %s failed (%s); retrying once",
                    endpoint,
                    type(ex).__name__,
                )
                await asyncio.sleep(REQUEST_RETRY_DELAY)
                continue
            except Exception as ex:
                raise IOError(f"GET {url} failed: {type(ex).__name__}: {ex}") from ex

            if status == 204:
                return None

            if status == 401:
                if refreshed or not allow_refresh:
                    suffix = " after token refresh" if refreshed else ""
                    raise SessionExpiredException(
                        f"API returned 401 for {endpoint}{suffix}",
                        status_code=401,
                    )
                refreshed = True
                _LOGGER.warning(
                    "Mobile Link rejected the access token for %s; "
                    "forcing one token refresh",
                    endpoint,
                )
                # Outside the transport try/except above on purpose: an
                # InvalidGrantError here must reach the coordinator as
                # InvalidCredentialsException (-> reauth), not as IOError.
                try:
                    access_token = await self._auth.force_refresh(access_token)
                except InvalidGrantError as ex:
                    raise InvalidCredentialsException(str(ex)) from ex
                continue

            if status != 200:
                raise SessionExpiredException(
                    f"API returned status code {status} for {endpoint}: {data}",
                    status_code=status,
                )

            _LOGGER.debug("getEndpoint %s", json.dumps(data))
            return data

    async def _get(self, url: str, access_token: str) -> tuple[int, object]:
        """GET `url`; return (status, JSON body for 200, text excerpt otherwise)."""
        # Bearer is intentional here, even though this access token is
        # DPoP-*bound* (authorize sends dpop_jkt, so the token carries a
        # cnf.jkt claim). Probed 2026-06-25 (probe_rs_dpop.py): the MobileLink
        # resource server does NOT implement DPoP — `Authorization: DPoP` + a
        # valid `ath` proof 401s, identically to a wrong-key proof (so it's
        # rejecting the scheme, not validating proofs), while Bearer with the
        # same bound token returns 200. Do NOT "finish" the dormant
        # DPoPKey.sign_proof(access_token=...)/ath path by switching this to the
        # DPoP scheme: it would 401 every poll for every user on the next
        # refresh. Re-probe first; only wire a resource-side proof if the RS has
        # started honoring DPoP (200 on a valid proof, or a use_dpop_nonce
        # challenge).
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
            "User-Agent": USER_AGENT_API,
        }
        async with self._session.get(
            url, headers=headers, timeout=REQUEST_TIMEOUT
        ) as response:
            if response.status == 200:
                return response.status, await response.json()
            if response.status in (204, 401):
                return response.status, None
            body = ""
            try:
                body = (await response.text())[:200]
            except Exception:
                pass
            return response.status, body

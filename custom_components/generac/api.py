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
import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Generic
from typing import TypeVar

import aiohttp
from dacite import from_dict

from .auth import GeneracAuth
from .auth import InvalidGrantError
from .auth import REQUEST_TIMEOUT
from .auth import USER_AGENT_API
from .const import ALLOWED_DEVICES
from .const import API_BASE
from .const import DEVICE_TYPE_GENERATOR
from .const import EXERCISE_SCHEDULE_MIN_INTERVAL_SECONDS
from .const import MAINTENANCE_DETAILS_MIN_INTERVAL_SECONDS
from .const import SPECIFICATIONS_MIN_INTERVAL_SECONDS
from .const import STATUS_HISTORY_MIN_INTERVAL_SECONDS
from .const import WARRANTY_MIN_INTERVAL_SECONDS
from .models import Apparatus
from .models import ApparatusAttribute
from .models import ApparatusDetail
from .models import ApparatusInfo
from .models import ApparatusProperty
from .models import ApparatusWarranty
from .models import ExerciseSchedule
from .models import Item
from .models import MaintenanceScheduleItem
from .models import StatusHistoryEvent

REQUEST_RETRY_DELAY = 1

_LOGGER: logging.Logger = logging.getLogger(__package__)


def _is_http_success(status_code: int) -> bool:
    """Return True for any HTTP 2xx success status (200 OK, 202 Accepted, 204 No Content)."""
    return 200 <= status_code < 300


def _opt_int(val: object) -> int | None:
    """Return `val` if it is a non-boolean int, else None."""
    return val if isinstance(val, int) and not isinstance(val, bool) else None


def _opt_bool(val: object) -> bool | None:
    """Return `val` if it is a bool, else None."""
    return val if isinstance(val, bool) else None


def _opt_str(val: object) -> str | None:
    """Return `val` if it is a str, else None."""
    return val if isinstance(val, str) else None


def _opt_str_or_int(val: object) -> str | int | None:
    """Return `val` if it is a str or non-boolean int, else None."""
    if isinstance(val, str):
        return val
    return _opt_int(val)


def _opt_scalar(val: object) -> int | float | str | None:
    """Return `val` if it is a str or non-boolean finite int/float, else None."""
    if isinstance(val, str):
        return val
    if isinstance(val, int) and not isinstance(val, bool):
        return val
    if isinstance(val, float) and math.isfinite(val):
        return val
    return None


def _parse_exercise_schedule(payload: dict) -> ExerciseSchedule | None:
    """Parse `/Apparatus/exercise/{id}` payload field-by-field.

    Type mismatches on unused or unverified controller fields degrade only
    that field to `None` rather than discarding the entire schedule. Returns
    `None` if no schedule field parses to a valid value (so error or all-null
    stub payloads do not overwrite a cached schedule).
    """
    schedule_is_set = _opt_bool(payload.get("scheduleIsSet"))
    interval = _opt_int(payload.get("interval"))
    day = _opt_int(payload.get("day"))
    time_utc = _opt_str(payload.get("timeUtc"))
    time_zone_offset = _opt_scalar(payload.get("timeZoneOffset"))
    duration = _opt_scalar(payload.get("duration"))
    low_speed_enabled = _opt_bool(payload.get("lowSpeedEnabled"))
    smart_exercise_enabled = _opt_bool(payload.get("smartExerciseEnabled"))
    transfer_interval = _opt_int(payload.get("transferInterval"))

    if all(
        value is None
        for value in (
            schedule_is_set,
            interval,
            day,
            time_utc,
            time_zone_offset,
            duration,
            low_speed_enabled,
            smart_exercise_enabled,
            transfer_interval,
        )
    ):
        return None

    return ExerciseSchedule(
        apparatusId=_opt_int(payload.get("apparatusId")),
        apparatusName=_opt_str(payload.get("apparatusName")),
        apparatusPanelId=_opt_str_or_int(payload.get("apparatusPanelId")),
        apparatusStatus=_opt_int(payload.get("apparatusStatus")),
        isConnected=_opt_bool(payload.get("isConnected")),
        scheduleIsSet=schedule_is_set,
        interval=interval,
        day=day,
        timeUtc=time_utc,
        timeZoneOffset=time_zone_offset,
        statusLabel=_opt_str(payload.get("statusLabel")),
        duration=duration,
        lowSpeedEnabled=low_speed_enabled,
        smartExerciseEnabled=smart_exercise_enabled,
        transferInterval=transfer_interval,
    )


def _should_throttle_http_status(status_code: int | None) -> bool:
    """Return True for non-timeout HTTP 4xx errors that should be throttled immediately.

    Unsupported controllers, free-tier accounts, and rate limits return 4xx
    codes (such as 401, 403, 404, 429) and should not be polled on every cycle.
    HTTP 408 Request Timeout and 5xx server errors are treated as transient so
    the next poll can retry once.
    """
    return status_code is not None and 400 <= status_code < 500 and status_code != 408


_T = TypeVar("_T")
_UNSET = object()


@dataclass
class _ThrottledCacheEntry(Generic[_T]):
    """Per-generator throttle and cache state for an auxiliary endpoint."""

    value: _T | None = None
    last_fetch: float | None = None
    last_state: object = _UNSET
    transient_retried: bool = False
    generation: int = 0


class _ThrottledDeviceCache(Generic[_T]):
    """Throttled per-generator cache with one-shot retry for transient errors.

    Supports optional state-change triggers, explicit invalidation with a
    generation counter to ignore stale in-flight fetches, and an optional
    copy helper for mutable cached values such as lists.
    """

    def __init__(
        self,
        min_interval_seconds: float,
        *,
        copy_value: Callable[[_T], _T] | None = None,
    ) -> None:
        self._min_interval_seconds = min_interval_seconds
        self._copy_value = copy_value
        self._entries: dict[str, _ThrottledCacheEntry[_T]] = {}

    def prune(self, active_ids: set[str]) -> None:
        """Drop cache state for devices no longer present in the account."""
        for stale_id in [key for key in self._entries if key not in active_ids]:
            del self._entries[stale_id]

    def invalidate(self, device_id: str) -> None:
        """Clear throttling for a generator so the next poll refreshes it."""
        entry = self._entries.setdefault(device_id, _ThrottledCacheEntry())
        entry.generation += 1
        entry.last_fetch = None
        entry.transient_retried = False

    def generation(self, device_id: str) -> int:
        """Return the current invalidation generation for a generator."""
        entry = self._entries.get(device_id)
        return entry.generation if entry is not None else 0

    def should_fetch(
        self, device_id: str, now: float, *, state: object = _UNSET
    ) -> bool:
        """Return True when the generator's cached value should be fetched now."""
        entry = self._entries.get(device_id)
        if entry is None:
            return True
        state_changed = (
            state is not _UNSET
            and entry.last_state is not _UNSET
            and entry.last_state != state
        )
        interval_elapsed = (
            entry.last_fetch is None
            or (now - entry.last_fetch) >= self._min_interval_seconds
        )
        return state_changed or interval_elapsed

    def record_result(
        self,
        device_id: str,
        now: float,
        value: _T | None,
        *,
        should_throttle: bool,
        state: object = _UNSET,
        generation: int | None = None,
    ) -> None:
        """Record a fetch result, ignoring stale writes when `generation` mismatches."""
        entry = self._entries.setdefault(device_id, _ThrottledCacheEntry())
        if generation is not None and entry.generation != generation:
            return
        if should_throttle or entry.transient_retried:
            entry.transient_retried = False
            entry.last_fetch = now
            if state is not _UNSET:
                entry.last_state = state
        else:
            entry.transient_retried = True
        if value is not None:
            entry.value = (
                self._copy_value(value) if self._copy_value is not None else value
            )

    def get(self, device_id: str) -> _T | None:
        """Return the cached value for a generator, if any."""
        entry = self._entries.get(device_id)
        if entry is None or entry.value is None:
            return None
        if self._copy_value is not None:
            return self._copy_value(entry.value)
        return entry.value


class GeneracApiError(Exception):
    """Raised when a Generac Mobile Link API request fails."""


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
        self._status_history_cache: _ThrottledDeviceCache[
            list[StatusHistoryEvent]
        ] = _ThrottledDeviceCache(STATUS_HISTORY_MIN_INTERVAL_SECONDS, copy_value=list)
        self._maintenance_cache: _ThrottledDeviceCache[
            list[MaintenanceScheduleItem]
        ] = _ThrottledDeviceCache(
            MAINTENANCE_DETAILS_MIN_INTERVAL_SECONDS, copy_value=list
        )
        self._exercise_schedule_cache: _ThrottledDeviceCache[
            ExerciseSchedule
        ] = _ThrottledDeviceCache(EXERCISE_SCHEDULE_MIN_INTERVAL_SECONDS)
        self._specifications_cache: _ThrottledDeviceCache[
            ApparatusInfo
        ] = _ThrottledDeviceCache(SPECIFICATIONS_MIN_INTERVAL_SECONDS)
        self._warranty_cache: _ThrottledDeviceCache[
            ApparatusWarranty
        ] = _ThrottledDeviceCache(WARRANTY_MIN_INTERVAL_SECONDS)

    def invalidate_maintenance_details(self, device_id: str) -> None:
        """Clear the maintenance details throttle for a generator so the next poll refreshes it."""
        self._maintenance_cache.invalidate(device_id)

    def invalidate_exercise_schedule(self, device_id: str) -> None:
        """Clear the exercise schedule throttle for a generator so the next poll refreshes it."""
        self._exercise_schedule_cache.invalidate(device_id)

    async def async_get_data(self) -> dict[str, Item] | None:
        """Top-level entry point used by the coordinator."""
        data = await self.get_device_data()
        if isinstance(data, dict):
            await self._async_attach_status_history(data)
            await self._async_attach_maintenance_details(data)
            await self._async_attach_exercise_schedule(data)
            await self._async_attach_specifications(data)
            await self._async_attach_warranty(data)
        return data

    async def _async_attach_status_history(self, data: dict[str, Item]) -> None:
        """Fetch and attach throttled status history for generators.

        Fetches on the first poll, immediately whenever a generator's status or
        error code changes, and otherwise at most once per
        `STATUS_HISTORY_MIN_INTERVAL_SECONDS` so fast active/boost polling does
        not hammer the history endpoint.
        """
        self._status_history_cache.prune(set(data))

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
            if self._status_history_cache.should_fetch(
                device_id, now, state=current_state
            ):
                events, should_throttle = await self._get_status_history_result(
                    item.apparatus.apparatusId,
                    allow_refresh=False,
                )
                self._status_history_cache.record_result(
                    device_id,
                    now,
                    events,
                    should_throttle=should_throttle,
                    state=current_state,
                )

            cached = self._status_history_cache.get(device_id)
            if cached is not None:
                item.statusHistory = cached

    async def _async_attach_maintenance_details(self, data: dict[str, Item]) -> None:
        """Fetch and attach throttled maintenance schedules for generators.

        Fetches on the first poll, whenever `hasMaintenanceAlert` changes, after
        explicit invalidation (alert clear or service reset), and otherwise at
        most once per `MAINTENANCE_DETAILS_MIN_INTERVAL_SECONDS`.
        """
        self._maintenance_cache.prune(set(data))

        now = time.monotonic()
        for device_id, item in data.items():
            if item.apparatus.type != DEVICE_TYPE_GENERATOR:
                continue
            if item.apparatus.apparatusId is None:
                continue

            current_alert = item.apparatusDetail.hasMaintenanceAlert
            if self._maintenance_cache.should_fetch(
                device_id, now, state=current_alert
            ):
                gen = self._maintenance_cache.generation(device_id)
                schedule, should_throttle = await self._get_maintenance_details_result(
                    item.apparatus.apparatusId,
                    allow_refresh=False,
                )
                self._maintenance_cache.record_result(
                    device_id,
                    now,
                    schedule,
                    should_throttle=should_throttle,
                    state=current_alert,
                    generation=gen,
                )

            cached = self._maintenance_cache.get(device_id)
            if cached is not None:
                item.maintenanceSchedule = cached

    async def _async_attach_exercise_schedule(self, data: dict[str, Item]) -> None:
        """Fetch and attach throttled exercise schedules for generators."""
        self._exercise_schedule_cache.prune(set(data))

        now = time.monotonic()
        for device_id, item in data.items():
            if item.apparatus.type != DEVICE_TYPE_GENERATOR:
                continue
            if item.apparatus.apparatusId is None:
                continue

            if self._exercise_schedule_cache.should_fetch(device_id, now):
                gen = self._exercise_schedule_cache.generation(device_id)
                schedule, should_throttle = await self._get_exercise_schedule_result(
                    item.apparatus.apparatusId,
                    allow_refresh=False,
                )
                self._exercise_schedule_cache.record_result(
                    device_id,
                    now,
                    schedule,
                    should_throttle=should_throttle,
                    generation=gen,
                )

            cached = self._exercise_schedule_cache.get(device_id)
            if cached is not None:
                item.exerciseSchedule = cached

    async def _async_attach_specifications(self, data: dict[str, Item]) -> None:
        """Fetch and attach throttled technical specifications for generators."""
        self._specifications_cache.prune(set(data))

        now = time.monotonic()
        for device_id, item in data.items():
            if item.apparatus.type != DEVICE_TYPE_GENERATOR:
                continue
            if item.apparatus.apparatusId is None:
                continue

            if self._specifications_cache.should_fetch(device_id, now):
                specs, should_throttle = await self._get_specifications_result(
                    item.apparatus.apparatusId,
                    allow_refresh=False,
                )
                self._specifications_cache.record_result(
                    device_id,
                    now,
                    specs,
                    should_throttle=should_throttle,
                )

            cached = self._specifications_cache.get(device_id)
            if cached is not None:
                item.specifications = cached

    async def _async_attach_warranty(self, data: dict[str, Item]) -> None:
        """Fetch and attach throttled warranty details for generators."""
        self._warranty_cache.prune(set(data))

        now = time.monotonic()
        for device_id, item in data.items():
            if item.apparatus.type != DEVICE_TYPE_GENERATOR:
                continue
            if item.apparatus.apparatusId is None:
                continue

            if self._warranty_cache.should_fetch(device_id, now):
                warranty, should_throttle = await self._get_warranty_result(
                    item.apparatus.apparatusId,
                    allow_refresh=False,
                )
                self._warranty_cache.record_result(
                    device_id,
                    now,
                    warranty,
                    should_throttle=should_throttle,
                )

            cached = self._warranty_cache.get(device_id)
            if cached is not None:
                item.warranty = cached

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
            return None, _should_throttle_http_status(ex.status_code)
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

    async def get_maintenance_details(
        self,
        apparatus_id: int,
        *,
        page_number: int = 1,
        page_size: int = 3,
        accept_language: str = "en",
    ) -> list[MaintenanceScheduleItem] | None:
        """Fetch the official maintenance schedule for a generator.

        Returns `None` when the endpoint returns HTTP 204, an unsupported/non-200
        status, a transient error, or a malformed payload so unsupported or
        free-tier accounts do not break normal device polling.
        """
        schedule, _ = await self._get_maintenance_details_result(
            apparatus_id,
            page_number=page_number,
            page_size=page_size,
            accept_language=accept_language,
        )
        return schedule

    async def _get_maintenance_details_result(
        self,
        apparatus_id: int,
        *,
        page_number: int = 1,
        page_size: int = 3,
        accept_language: str = "en",
        allow_refresh: bool = True,
    ) -> tuple[list[MaintenanceScheduleItem] | None, bool]:
        """Fetch maintenance schedule and return `(schedule, should_throttle)`."""
        endpoint = (
            f"/Apparatus/maintenanceDetails/{apparatus_id}"
            f"?pageNumber={page_number}&pageSize={page_size}"
            f"&acceptLanguage={accept_language}"
        )
        try:
            payload = await self.get_endpoint(endpoint, allow_refresh=allow_refresh)
        except SessionExpiredException as ex:
            _LOGGER.warning(
                "Maintenance details unavailable for generator %s: %s",
                apparatus_id,
                ex,
            )
            return None, _should_throttle_http_status(ex.status_code)
        except (OSError, RuntimeError) as ex:
            _LOGGER.warning(
                "Maintenance details unavailable for generator %s: %s",
                apparatus_id,
                ex,
            )
            return None, False

        if payload is None:
            return None, True
        if not isinstance(payload, dict):
            _LOGGER.warning(
                "Unexpected maintenanceDetails payload for generator %s: %s",
                apparatus_id,
                type(payload).__name__,
            )
            return None, True

        raw_schedule = payload.get("maintenanceSchedule")
        if not isinstance(raw_schedule, list):
            _LOGGER.warning(
                "Missing or invalid maintenanceSchedule list for generator %s",
                apparatus_id,
            )
            return None, True

        schedule: list[MaintenanceScheduleItem] = []
        for raw_entry in raw_schedule:
            if not isinstance(raw_entry, dict):
                continue
            try:
                schedule.append(from_dict(MaintenanceScheduleItem, raw_entry))
            except Exception as ex:
                _LOGGER.warning(
                    "Skipping malformed maintenanceSchedule entry for generator %s: %s",
                    apparatus_id,
                    ex,
                )
        return schedule, True

    async def get_exercise_schedule(self, apparatus_id: int) -> ExerciseSchedule | None:
        """Fetch the configured exercise schedule for a generator.

        Returns `None` when the endpoint returns HTTP 204, an unsupported/non-200
        status, a transient error, or a malformed payload so unsupported or
        free-tier accounts do not break normal device polling.
        """
        schedule, _ = await self._get_exercise_schedule_result(apparatus_id)
        return schedule

    async def _get_exercise_schedule_result(
        self,
        apparatus_id: int,
        *,
        allow_refresh: bool = True,
    ) -> tuple[ExerciseSchedule | None, bool]:
        """Fetch exercise schedule and return `(schedule, should_throttle)`."""
        endpoint = f"/Apparatus/exercise/{apparatus_id}"
        try:
            payload = await self.get_endpoint(endpoint, allow_refresh=allow_refresh)
        except SessionExpiredException as ex:
            _LOGGER.warning(
                "Exercise schedule unavailable for generator %s: %s",
                apparatus_id,
                ex,
            )
            return None, _should_throttle_http_status(ex.status_code)
        except (OSError, RuntimeError) as ex:
            _LOGGER.warning(
                "Exercise schedule unavailable for generator %s: %s",
                apparatus_id,
                ex,
            )
            return None, False

        if payload is None:
            return None, True
        if not isinstance(payload, dict):
            _LOGGER.warning(
                "Unexpected exercise schedule payload for generator %s: %s",
                apparatus_id,
                type(payload).__name__,
            )
            return None, True

        schedule = _parse_exercise_schedule(payload)
        if schedule is None:
            _LOGGER.warning(
                "Malformed exercise schedule payload for generator %s",
                apparatus_id,
            )
            return None, True
        return schedule, True

    async def get_specifications(self, apparatus_id: int) -> ApparatusInfo | None:
        """Fetch technical specifications for a generator.

        Returns `None` when the endpoint returns HTTP 204, an unsupported/non-200
        status, a transient error, or a malformed payload so unsupported
        controllers do not break normal device polling.
        """
        specs, _ = await self._get_specifications_result(apparatus_id)
        return specs

    async def _get_specifications_result(
        self,
        apparatus_id: int,
        *,
        allow_refresh: bool = True,
    ) -> tuple[ApparatusInfo | None, bool]:
        """Fetch specifications and return `(specifications, should_throttle)`."""
        endpoint = f"/Apparatus/specifications/{apparatus_id}"
        try:
            payload = await self.get_endpoint(endpoint, allow_refresh=allow_refresh)
        except SessionExpiredException as ex:
            _LOGGER.warning(
                "Specifications unavailable for generator %s: %s",
                apparatus_id,
                ex,
            )
            return None, _should_throttle_http_status(ex.status_code)
        except (OSError, RuntimeError) as ex:
            _LOGGER.warning(
                "Specifications unavailable for generator %s: %s",
                apparatus_id,
                ex,
            )
            return None, False

        if payload is None:
            return None, True
        if not isinstance(payload, dict):
            _LOGGER.warning(
                "Unexpected specifications payload for generator %s: %s",
                apparatus_id,
                type(payload).__name__,
            )
            return None, True

        raw_props = payload.get("properties")
        properties: list[ApparatusProperty] | None = None
        if isinstance(raw_props, list):
            properties = []
            for raw_prop in raw_props:
                if not isinstance(raw_prop, dict):
                    continue
                try:
                    properties.append(from_dict(ApparatusProperty, raw_prop))
                except Exception as ex:
                    _LOGGER.warning(
                        "Skipping malformed specifications property for generator %s: %s",
                        apparatus_id,
                        ex,
                    )

        raw_attrs = payload.get("attributes")
        attributes: list[ApparatusAttribute] | None = None
        if isinstance(raw_attrs, list):
            attributes = []
            for raw_attr in raw_attrs:
                if not isinstance(raw_attr, dict):
                    continue
                try:
                    attributes.append(from_dict(ApparatusAttribute, raw_attr))
                except Exception as ex:
                    _LOGGER.warning(
                        "Skipping malformed specifications attribute for generator %s: %s",
                        apparatus_id,
                        ex,
                    )

        sanitized = {
            key: payload.get(key)
            for key in ("apparatusId", "apparatusName", "productType", "description")
            if key in payload
        }
        try:
            specs = from_dict(ApparatusInfo, sanitized)
        except Exception as ex:
            _LOGGER.warning(
                "Malformed specifications payload for generator %s: %s",
                apparatus_id,
                ex,
            )
            return None, True
        specs.properties = properties
        specs.attributes = attributes
        return specs, True

    async def get_warranty(self, apparatus_id: int) -> ApparatusWarranty | None:
        """Fetch warranty details for a generator.

        Returns `None` when the endpoint returns HTTP 204, an unsupported/non-200
        status, a transient error, or a malformed payload so unsupported or
        unregistered units do not break normal device polling.
        """
        warranty, _ = await self._get_warranty_result(apparatus_id)
        return warranty

    async def _get_warranty_result(
        self,
        apparatus_id: int,
        *,
        allow_refresh: bool = True,
    ) -> tuple[ApparatusWarranty | None, bool]:
        """Fetch warranty details and return `(warranty, should_throttle)`."""
        endpoint = f"/Apparatus/{apparatus_id}/warranty"
        try:
            payload = await self.get_endpoint(endpoint, allow_refresh=allow_refresh)
        except SessionExpiredException as ex:
            _LOGGER.warning(
                "Warranty details unavailable for generator %s: %s",
                apparatus_id,
                ex,
            )
            return None, _should_throttle_http_status(ex.status_code)
        except (OSError, RuntimeError) as ex:
            _LOGGER.warning(
                "Warranty details unavailable for generator %s: %s",
                apparatus_id,
                ex,
            )
            return None, False

        if payload is None:
            return None, True
        if not isinstance(payload, dict):
            _LOGGER.warning(
                "Unexpected warranty payload for generator %s: %s",
                apparatus_id,
                type(payload).__name__,
            )
            return None, True

        try:
            return from_dict(ApparatusWarranty, payload), True
        except Exception as ex:
            _LOGGER.warning(
                "Malformed warranty payload for generator %s: %s",
                apparatus_id,
                ex,
            )
            return None, True

    async def clear_maintenance_alert(self, apparatus_id: int) -> None:
        """Clear the active cloud maintenance alert for a generator."""
        await self.delete_endpoint(f"/Apparatus/{apparatus_id}/clearMaintenanceAlert")

    async def delete_endpoint(
        self, endpoint: str, *, allow_refresh: bool = True
    ) -> None:
        try:
            access_token = await self._auth.ensure_access_token()
        except InvalidGrantError as ex:
            raise InvalidCredentialsException(str(ex)) from ex

        url = API_BASE + endpoint
        refreshed = False
        while True:
            try:
                status, data = await self._delete(url, access_token)
            except Exception as ex:
                raise GeneracApiError(
                    f"DELETE {url} failed: {type(ex).__name__}: {ex}"
                ) from ex

            # Accept any 2xx status (e.g. 200 OK, 202 Accepted, 204 No Content).
            if _is_http_success(status):
                return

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
                try:
                    access_token = await self._auth.force_refresh(access_token)
                except InvalidGrantError as ex:
                    raise InvalidCredentialsException(str(ex)) from ex
                continue

            raise SessionExpiredException(
                f"API returned status code {status} for {endpoint}: {data}",
                status_code=status,
            )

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

    async def _delete(self, url: str, access_token: str) -> tuple[int, object]:
        """DELETE `url`; return (status, text excerpt on non-2xx/401)."""
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
            "User-Agent": USER_AGENT_API,
        }
        async with self._session.delete(
            url, headers=headers, timeout=REQUEST_TIMEOUT
        ) as response:
            if _is_http_success(response.status) or response.status == 401:
                return response.status, None
            body = ""
            try:
                body = (await response.text())[:200]
            except Exception:
                pass
            return response.status, body

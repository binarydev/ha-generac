"""Shared helpers for the Generac integration."""
from __future__ import annotations

import logging
import math
import re
from collections.abc import Mapping
from typing import Any

from aiohttp import ClientSession
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import aiohttp_client

from .models import ApparatusDetail
from .models import ApparatusInfo
from .models import ApparatusStatus
from .models import Item

_LOGGER = logging.getLogger(__package__)


async def async_client_session(hass: HomeAssistant) -> ClientSession:
    """Return Home Assistant's shared aiohttp ClientSession."""
    return aiohttp_client.async_get_clientsession(hass)


def entry_options(entry: ConfigEntry | None) -> Mapping[str, Any]:
    """Return ConfigEntry options as a Mapping, tolerating MagicMock entries in tests."""
    options = getattr(entry, "options", None)
    return options if isinstance(options, Mapping) else {}


def _matches_property_type(prop_type: Any, expected: int) -> bool:
    """Return True if a property type code matches expected (int or numeric string)."""
    if isinstance(prop_type, bool):
        return False
    if isinstance(prop_type, int):
        return prop_type == expected
    if isinstance(prop_type, str):
        return prop_type.strip() == str(int(expected))
    return False


def get_detail_property_value(item: Item, property_type: int) -> Any:
    """Return a detail property value by its Mobile Link type code."""
    props = getattr(getattr(item, "apparatusDetail", None), "properties", None)
    if props is None:
        return None
    return next(
        (
            prop.value
            for prop in props
            if _matches_property_type(prop.type, property_type)
        ),
        None,
    )


def safe_float(val: Any, label: str = "") -> float | None:
    """Best-effort float conversion; return None on bad or non-finite data."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        result = float(val)
    else:
        if isinstance(val, str) and val.strip().endswith("%"):
            val = val.strip()[:-1].strip()
        try:
            result = float(val)
        except (TypeError, ValueError) as ex:
            _LOGGER.debug(
                "Could not convert %s sensor value %r to float: %s", label, val, ex
            )
            return None
    if not math.isfinite(result):
        return None
    return result


def safe_int_option(
    options: Mapping[str, Any],
    key: str,
    default: int,
    *,
    min_value: int | None = None,
) -> int:
    """Read an integer option defensively, falling back to default on bad values."""
    raw = options.get(key, default)
    if (
        raw is None
        or isinstance(raw, bool)
        or (isinstance(raw, float) and not math.isfinite(raw))
    ):
        value = default
    else:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = default
    if min_value is not None:
        return max(min_value, value)
    return value


def safe_float_option(
    options: Mapping[str, Any],
    key: str,
    default: float,
    *,
    min_value: float | None = None,
) -> float:
    """Read a finite float option defensively, falling back to default on bad values."""
    parsed = safe_float(options.get(key, default), key)
    value = default if parsed is None else parsed
    if min_value is not None:
        return max(min_value, value)
    return value


# Generac Start/Stop (Run) Log operational event codes (0x28-0x2E) that
# Mobile Link can surface in `eCodeLabel` during/after normal runs
# (e.g., 46 = Running - Exercise, 42 = Stopped - Auto).
# 47 (0x2F = Stopped - Alarm) is intentionally NOT excluded.
_NON_FAULT_RUN_LOG_CODES = frozenset({40, 41, 42, 43, 44, 45, 46})
# Generator `apparatusStatus` values representing normal healthy operation:
# 1 = Ready, 2 = Running, 3 = Exercising.
_HEALTHY_GENERATOR_STATUSES = frozenset(
    {
        ApparatusStatus.READY,
        ApparatusStatus.RUNNING,
        ApparatusStatus.EXERCISING,
    }
)


def get_active_error_code(detail: ApparatusDetail | None) -> str | None:
    """Return the active fault/warning E-code from `eCodeLabel`, or None.

    Suppresses non-fault controller Run Log event codes (40-46) and suppresses
    stale codes while the generator reports a healthy operational status
    (Ready/Running/Exercising without an active warning).
    """
    if detail is None:
        return None
    code = detail.eCodeLabel
    if not isinstance(code, str):
        return None
    stripped = code.strip()
    if not stripped:
        return None
    digits = stripped[1:] if stripped[:1] in ("E", "e") else stripped
    if (
        digits.isascii()
        and digits.isdigit()
        and int(digits) in _NON_FAULT_RUN_LOG_CODES
    ):
        return None
    if (
        detail.apparatusStatus in _HEALTHY_GENERATOR_STATUSES
        and detail.showWarning is not True
    ):
        return None
    return stripped


_MAC_COLON_RE = re.compile(r"^(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}$")
_MAC_HYPHEN_RE = re.compile(r"^(?:[0-9a-fA-F]{2}-){5}[0-9a-fA-F]{2}$")
_MAC_DOTTED_RE = re.compile(r"^(?:[0-9a-fA-F]{4}\.){2}[0-9a-fA-F]{4}$")
_MAC_COMPACT_RE = re.compile(r"^[0-9a-fA-F]{12}$")
_MAC_NAME_TOKENS = frozenset({"mac", "macaddress", "macaddr"})
_NON_DEVICE_MAC_TOKENS = frozenset({"gateway", "router", "ap", "bssid"})


def property_name_tokens(name: str) -> set[str]:
    """Split a property name on separators and camelCase boundaries into lowercase tokens."""
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    spaced = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", spaced)
    return {tok for tok in re.split(r"[^a-zA-Z0-9]+", spaced.lower()) if tok}


def is_formatted_mac_address(value: str) -> bool:
    """Return True if value looks like a separated MAC address (colon, hyphen, or dotted)."""
    cleaned = value.strip()
    return bool(
        _MAC_COLON_RE.match(cleaned)
        or _MAC_HYPHEN_RE.match(cleaned)
        or _MAC_DOTTED_RE.match(cleaned)
    )


def normalize_mac_address(raw: Any) -> str | None:
    """Validate and normalize a 48-bit unicast MAC address, rejecting zero/multicast values."""
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not (
        _MAC_COLON_RE.match(cleaned)
        or _MAC_HYPHEN_RE.match(cleaned)
        or _MAC_DOTTED_RE.match(cleaned)
        or _MAC_COMPACT_RE.match(cleaned)
    ):
        return None
    hex_digits = re.sub(r"[:.-]", "", cleaned).lower()
    if hex_digits == "000000000000" or (int(hex_digits[:2], 16) & 1) != 0:
        return None
    return ":".join(hex_digits[i : i + 2] for i in range(0, 12, 2))


def extract_specifications_mac(specs: ApparatusInfo | None) -> str | None:
    """Return a validated, normalized unicast MAC address from specifications, or None."""
    if specs is None or not specs.properties:
        return None
    for prop in specs.properties:
        if not isinstance(prop.name, str):
            continue
        tokens = property_name_tokens(prop.name)
        if not (tokens & _MAC_NAME_TOKENS) or (tokens & _NON_DEVICE_MAC_TOKENS):
            continue
        mac = normalize_mac_address(prop.value)
        if mac is not None:
            return mac
    return None

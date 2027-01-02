"""Diagnostics support for Generac."""
from __future__ import annotations

import ipaddress
from dataclasses import asdict
from email.utils import parseaddr
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .coordinator import GeneracDataUpdateCoordinator
from .models import ApparatusDetailsPropertyType
from .utils import is_formatted_mac_address
from .utils import property_name_tokens


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator: GeneracDataUpdateCoordinator | None = hass.data.get(DOMAIN, {}).get(
        entry.entry_id
    )
    if coordinator is None:
        return {
            "status": "not_loaded",
            "data": {},
        }

    diagnostics_data = {
        "status": "loaded",
        # Keyed by position: the coordinator keys devices by apparatusId,
        # which is itself redacted below.
        "data": redact(
            {
                f"device_{index}": asdict(item)
                for index, item in enumerate((coordinator.data or {}).values())
            },
            False,
        ),
    }

    return diagnostics_data


DataDict = dict[str, "str | DataDict"]


def redact(data: Any, redact_all: bool) -> Any:
    if isinstance(data, dict):
        return redact_dict(data, redact_all)
    if isinstance(data, list):
        return redact_array(data, redact_all)
    if isinstance(data, str):
        _, address = parseaddr(data)
        if "@" in address:
            return "REDACTED_EMAIL"
        if is_ipv4(data):
            return "REDACTED_IPV4"
        if is_ipv6(data):
            return "REDACTED_IPV6"
        if is_formatted_mac_address(data):
            return "REDACTED_MAC"
    if redact_all:
        return "REDACTED"
    return data


def is_ipv4(s: str) -> bool:
    try:
        ipaddress.IPv4Network(s)
        return True
    except (TypeError, ValueError):
        return False


def is_ipv6(s: str) -> bool:
    try:
        ipaddress.IPv6Network(s)
        return True
    except (TypeError, ValueError):
        return False


_REDACTED_KEYS = {
    "deviceSsid",
    "serialNumber",
    "apparatusId",
    "panelId",
    "apparatusPanelId",
    "shortDeviceId",
    "deviceId",
    "address",
    "localizedAddress",
    "macAddress",
    "mac",
    "mac_address",
}

_REDACTED_DETAIL_PROPERTY_TYPES = {
    int(ApparatusDetailsPropertyType.WIFI_NAME),
}
_REDACTED_DETAIL_PROPERTY_TYPE_STRS = {
    str(prop_type) for prop_type in _REDACTED_DETAIL_PROPERTY_TYPES
}
_REDACTED_PROPERTY_NAME_TOKENS = frozenset(
    {
        "mac",
        "macaddress",
        "macaddr",
        "bssid",
        "serial",
        "serialnumber",
        "ssid",
        "imei",
        "iccid",
        "imsi",
    }
)


def _is_redacted_property_entry(data: dict) -> bool:
    """Return True if a serialized property dict holds a sensitive value."""
    if "value" not in data:
        return False
    prop_type = data.get("type")
    if isinstance(prop_type, int) and not isinstance(prop_type, bool):
        if prop_type in _REDACTED_DETAIL_PROPERTY_TYPES:
            return True
    elif isinstance(prop_type, str):
        if prop_type.strip() in _REDACTED_DETAIL_PROPERTY_TYPE_STRS:
            return True
    name = data.get("name")
    return isinstance(name, str) and bool(
        property_name_tokens(name) & _REDACTED_PROPERTY_NAME_TOKENS
    )


def redact_dict(data: dict, redact_all: bool) -> dict:
    redact_property_value = _is_redacted_property_entry(data)
    return {
        k: redact(v, True)
        if k in _REDACTED_KEYS or (redact_property_value and k == "value")
        else redact(v, redact_all)
        for k, v in data.items()
    }


def redact_array(data: list, redact_all: bool) -> list:
    return [redact(it, redact_all) for it in data]

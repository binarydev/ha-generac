"""Unit tests for shared Generac utility helpers."""
from types import MappingProxyType
from unittest.mock import MagicMock

import pytest
from custom_components.generac.models import Apparatus
from custom_components.generac.models import ApparatusDetail
from custom_components.generac.models import Item
from custom_components.generac.utils import async_client_session
from custom_components.generac.utils import entry_options
from custom_components.generac.utils import get_active_error_code
from custom_components.generac.utils import get_detail_property_value
from custom_components.generac.utils import safe_float
from custom_components.generac.utils import safe_float_option
from custom_components.generac.utils import safe_int_option
from homeassistant.core import HomeAssistant
from homeassistant.helpers import aiohttp_client


async def test_async_client_session_returns_shared_ha_session(
    hass: HomeAssistant,
) -> None:
    """async_client_session delegates to Home Assistant's shared aiohttp session."""
    session = await async_client_session(hass)
    assert session is aiohttp_client.async_get_clientsession(hass)


def test_entry_options_handles_mappings_and_non_mappings() -> None:
    """entry_options returns Mapping options and falls back to {} for mocks/None."""
    entry_dict = MagicMock()
    entry_dict.options = {"scan_interval": 300}
    assert entry_options(entry_dict) == {"scan_interval": 300}

    entry_proxy = MagicMock()
    entry_proxy.options = MappingProxyType({"scan_interval": 120})
    assert entry_options(entry_proxy) == {"scan_interval": 120}

    entry_mock = MagicMock()
    assert entry_options(entry_mock) == {}
    assert entry_options(None) == {}


def test_get_detail_property_value() -> None:
    """get_detail_property_value extracts by numeric type and tolerates missing props."""
    item_no_props = Item(
        apparatus=Apparatus(), apparatusDetail=ApparatusDetail(properties=None)
    )
    assert get_detail_property_value(item_no_props, 71) is None

    item = Item(
        apparatus=Apparatus(),
        apparatusDetail=ApparatusDetail(
            properties=[
                ApparatusDetail.Property(name="Run Hours", value="42.5", type=71),
                ApparatusDetail.Property(name="Battery", value=13.2, type=70),
                ApparatusDetail.Property(name="Fuel Type", value="1", type=" 88 "),
                ApparatusDetail.Property(name="Bool Type", value="bad", type=True),
                ApparatusDetail.Property(name="None Type", value="bad", type=None),
            ]
        ),
    )
    assert get_detail_property_value(item, 71) == "42.5"
    assert get_detail_property_value(item, 70) == 13.2
    assert get_detail_property_value(item, 88) == "1"
    assert get_detail_property_value(item, 1) is None
    assert get_detail_property_value(item, 95) is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        (True, None),
        (False, None),
        (42, 42.0),
        (13.4, 13.4),
        (" 75 % ", 75.0),
        ("12.5", 12.5),
        ("N/A", None),
        ({"bad": 1}, None),
        (float("nan"), None),
        (float("inf"), None),
        (float("-inf"), None),
    ],
)
def test_safe_float_variants(raw, expected) -> None:
    """safe_float parses finite numbers and percentages while rejecting bad values."""
    assert safe_float(raw, "test") == expected


def test_safe_int_option_with_and_without_min_value() -> None:
    """safe_int_option handles unclamped min_value=None, clamping, and malformed input."""
    # min_value=None returns value directly without clamping (including negative values)
    assert safe_int_option({"k": -5}, "k", 10, min_value=None) == -5
    assert safe_int_option({"k": "42"}, "k", 10) == 42
    assert safe_int_option({}, "k", 10) == 10

    # Clamping with min_value
    assert safe_int_option({"k": 5}, "k", 900, min_value=10) == 10
    assert safe_int_option({"k": 25}, "k", 900, min_value=10) == 25

    # Defensive fallbacks on None, bool, non-finite float, and non-numeric strings
    for bad in (None, True, False, float("nan"), float("inf"), "not-an-int", {}):
        assert safe_int_option({"k": bad}, "k", 16) == 16
        assert safe_int_option({"k": bad}, "k", 16, min_value=20) == 20


def test_safe_float_option_with_and_without_min_value() -> None:
    """safe_float_option handles unclamped min_value=None, clamping, and malformed input."""
    # min_value=None returns value directly without clamping (including negative values)
    assert safe_float_option({"k": -2.5}, "k", 12.2, min_value=None) == -2.5
    assert safe_float_option({"k": "11.8"}, "k", 12.2) == 11.8
    assert safe_float_option({"k": "50%"}, "k", 12.2) == 50.0
    assert safe_float_option({}, "k", 12.2) == 12.2

    # Clamping with min_value
    assert safe_float_option({"k": -1.0}, "k", 12.2, min_value=0.0) == 0.0
    assert safe_float_option({"k": 13.1}, "k", 12.2, min_value=0.0) == 13.1

    # Defensive fallbacks on None, bool, non-finite float, and non-numeric strings
    for bad in (None, True, False, float("nan"), float("inf"), "bad"):
        assert safe_float_option({"k": bad}, "k", 12.2) == 12.2
        assert safe_float_option({"k": bad}, "k", 12.2, min_value=15.0) == 15.0


def test_get_active_error_code_filtering() -> None:
    """get_active_error_code suppresses non-fault run-log codes and stale healthy codes."""
    assert get_active_error_code(None) is None
    assert get_active_error_code(ApparatusDetail(eCodeLabel=None)) is None
    assert get_active_error_code(ApparatusDetail(eCodeLabel="   ")) is None
    assert (
        get_active_error_code(
            ApparatusDetail(apparatusStatus=4, showWarning=True, eCodeLabel="42")
        )
        is None
    )
    assert (
        get_active_error_code(
            ApparatusDetail(apparatusStatus=4, showWarning=True, eCodeLabel="E46")
        )
        is None
    )
    assert (
        get_active_error_code(
            ApparatusDetail(apparatusStatus=1, showWarning=False, eCodeLabel="E1505")
        )
        is None
    )
    assert (
        get_active_error_code(
            ApparatusDetail(apparatusStatus=4, showWarning=True, eCodeLabel=" E1505 ")
        )
        == "E1505"
    )
    assert (
        get_active_error_code(
            ApparatusDetail(apparatusStatus=5, showWarning=False, eCodeLabel="47")
        )
        == "47"
    )

"""Test the Generac weather platform."""
from unittest.mock import MagicMock

import pytest
from custom_components.generac.const import DOMAIN
from custom_components.generac.models import Apparatus
from custom_components.generac.models import ApparatusDetail
from custom_components.generac.models import Item
from custom_components.generac.models import Weather
from custom_components.generac.weather import async_setup_entry
from custom_components.generac.weather import WeatherSensor
from homeassistant.const import UnitOfTemperature


def get_mock_item(icon_code: int, temperature: float, temperature_unit: str) -> Item:
    """Return a mock Item object."""
    return Item(
        apparatus=Apparatus(
            weather=Weather(
                iconCode=icon_code,
                temperature=Weather.Temperature(
                    value=temperature, unit=temperature_unit, unitType=1
                ),
            )
        ),
        apparatusDetail=ApparatusDetail(
            weather=Weather(
                iconCode=icon_code,
                temperature=Weather.Temperature(
                    value=temperature, unit=temperature_unit, unitType=1
                ),
            )
        ),
    )


async def test_weather_sensor(hass):
    """Test the weather sensor."""
    coordinator = MagicMock()
    entry = MagicMock()

    # Test sunny condition
    item = get_mock_item(1, 72.0, "F")
    sensor = WeatherSensor(coordinator, entry, "12345", item)
    assert sensor.condition == "sunny"
    assert sensor.native_temperature == 72.0
    assert sensor.native_temperature_unit == "°F"
    assert sensor.translation_key == "weather"

    # Test cloudy condition
    item = get_mock_item(7, 65.0, "C")
    sensor = WeatherSensor(coordinator, entry, "12345", item)
    assert sensor.condition == "cloudy"
    assert sensor.native_temperature == 65.0
    assert sensor.native_temperature_unit == "°C"

    # Test rainy condition
    item = get_mock_item(12, 50.0, "F")
    sensor = WeatherSensor(coordinator, entry, "12345", item)
    assert sensor.condition == "rainy"

    # Test snowy condition
    item = get_mock_item(19, 30.0, "F")
    sensor = WeatherSensor(coordinator, entry, "12345", item)
    assert sensor.condition == "snowy"

    # Test exceptional condition
    item = get_mock_item(99, 70.0, "F")
    sensor = WeatherSensor(coordinator, entry, "12345", item)
    assert sensor.condition == "exceptional"

    # Missing weather or temperature returns None rather than 0
    missing_weather = Item(apparatus=Apparatus(), apparatusDetail=ApparatusDetail())
    assert (
        WeatherSensor(coordinator, entry, "12345", missing_weather).native_temperature
        is None
    )

    # Explicit 0.0 temperature is preserved
    zero_temp = get_mock_item(1, 0.0, "C")
    assert (
        WeatherSensor(coordinator, entry, "12345", zero_temp).native_temperature == 0.0
    )


@pytest.mark.parametrize(
    ("icon_code", "expected"),
    [
        (1, "sunny"),
        (2, "partlycloudy"),
        (3, "partlycloudy"),
        (4, "partlycloudy"),
        (5, "fog"),
        (6, "partlycloudy"),
        (7, "cloudy"),
        (8, "cloudy"),
        (11, "fog"),
        (12, "rainy"),
        (13, "pouring"),
        (14, "rainy"),
        (15, "lightning-rainy"),
        (16, "lightning"),
        (17, "lightning"),
        (18, "rainy"),
        (19, "snowy"),
        (20, "snowy"),
        (21, "snowy"),
        (22, "snowy"),
        (23, "snowy"),
        (24, "snowy"),
        (25, "hail"),
        (26, "hail"),
        (29, "sleet"),
        (30, "sunny"),
        (31, "snowy"),
        (32, "windy"),
        (33, "clear-night"),
        (34, "cloudy"),
        (35, "cloudy"),
        (36, "cloudy"),
        (37, "fog"),
        (38, "cloudy"),
        (39, "rainy"),
        (40, "rainy"),
        (41, "lightning-rainy"),
        (42, "lightning-rainy"),
        (43, "snowy"),
        (44, "snowy"),
        (None, "exceptional"),
        (99, "exceptional"),
    ],
)
def test_weather_icon_code_conditions(icon_code, expected):
    """Every Mobile Link weather iconCode maps to the expected HA condition."""
    item = get_mock_item(icon_code, 70.0, "F")
    sensor = WeatherSensor(MagicMock(), MagicMock(), "12345", item)
    assert sensor.condition == expected


def test_weather_missing_weather_and_unit_defaults():
    """Missing weather/temperature/unit defaults condition and unit safely."""
    cases = [
        Item(apparatus=Apparatus(), apparatusDetail=ApparatusDetail()),
        Item(
            apparatus=Apparatus(weather=Weather(temperature=None, iconCode=None)),
            apparatusDetail=ApparatusDetail(
                weather=Weather(temperature=None, iconCode=None)
            ),
        ),
        Item(
            apparatus=Apparatus(
                weather=Weather(
                    temperature=Weather.Temperature(value=20.0, unit=None, unitType=1),
                    iconCode=None,
                )
            ),
            apparatusDetail=ApparatusDetail(
                weather=Weather(
                    temperature=Weather.Temperature(value=20.0, unit=None, unitType=1),
                    iconCode=None,
                )
            ),
        ),
    ]
    for item in cases:
        sensor = WeatherSensor(MagicMock(), MagicMock(), "12345", item)
        assert sensor.condition == "exceptional"
        assert sensor.native_temperature_unit == UnitOfTemperature.CELSIUS


async def test_weather_async_setup_entry(hass):
    """async_setup_entry registers WeatherSensor only for items with weather iconCode."""
    coordinator = MagicMock()
    coordinator.data = {
        "1": get_mock_item(1, 72.0, "F"),
        "2": Item(apparatus=Apparatus(), apparatusDetail=ApparatusDetail()),
    }
    entry = MagicMock()
    entry.entry_id = "entry1"
    hass.data[DOMAIN] = {"entry1": coordinator}

    added = []
    await async_setup_entry(hass, entry, added.extend)

    assert len(added) == 1
    assert isinstance(added[0], WeatherSensor)
    assert added[0].device_id == "1"

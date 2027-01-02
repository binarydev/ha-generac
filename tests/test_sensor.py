"""Test the Generac sensor platform."""
from datetime import date
from types import MappingProxyType
from unittest.mock import MagicMock

import pytest
from custom_components.generac.const import CONF_FUEL_BURN_RATE
from custom_components.generac.const import DEVICE_TYPE_GENERATOR
from custom_components.generac.const import DEVICE_TYPE_PROPANE_MONITOR
from custom_components.generac.const import DOMAIN
from custom_components.generac.models import Apparatus
from custom_components.generac.models import ApparatusAttribute
from custom_components.generac.models import ApparatusDetail
from custom_components.generac.models import ApparatusDetailsPropertyType
from custom_components.generac.models import ApparatusInfo
from custom_components.generac.models import ApparatusStatus
from custom_components.generac.models import ApparatusWarranty
from custom_components.generac.models import ExerciseSchedule
from custom_components.generac.models import Item
from custom_components.generac.models import MaintenanceScheduleItem
from custom_components.generac.models import StatusHistoryEvent
from custom_components.generac.models import Weather
from custom_components.generac.sensor import ActivationDateSensor
from custom_components.generac.sensor import AddressSensor
from custom_components.generac.sensor import async_setup_entry
from custom_components.generac.sensor import BatteryLevelSensor
from custom_components.generac.sensor import BatteryVoltageSensor
from custom_components.generac.sensor import CapacitySensor
from custom_components.generac.sensor import ConnectionTimeSensor
from custom_components.generac.sensor import DealerEmailSensor
from custom_components.generac.sensor import DealerNameSensor
from custom_components.generac.sensor import DealerPhoneSensor
from custom_components.generac.sensor import DeviceBatteryLevelSensor
from custom_components.generac.sensor import DeviceSsidSensor
from custom_components.generac.sensor import DeviceTypeSensor
from custom_components.generac.sensor import ErrorCodeSensor
from custom_components.generac.sensor import EstimatedRuntimeSensor
from custom_components.generac.sensor import ExerciseMinutesSensor
from custom_components.generac.sensor import ExerciseScheduleSensor
from custom_components.generac.sensor import format_timestamp
from custom_components.generac.sensor import FuelLevelSensor
from custom_components.generac.sensor import FuelTypeSensor
from custom_components.generac.sensor import G3FirmwareVersionSensor
from custom_components.generac.sensor import HoursUntilServiceSensor
from custom_components.generac.sensor import LastEventSensor
from custom_components.generac.sensor import LastReadingDateSensor
from custom_components.generac.sensor import LastSeenSensor
from custom_components.generac.sensor import ModelNumberSensor
from custom_components.generac.sensor import NextMaintenanceDateSensor
from custom_components.generac.sensor import OilLevelSensor
from custom_components.generac.sensor import OrientationSensor
from custom_components.generac.sensor import OutdoorTemperatureSensor
from custom_components.generac.sensor import PanelIDSensor
from custom_components.generac.sensor import ProtectionTimeSensor
from custom_components.generac.sensor import RatedPowerSensor
from custom_components.generac.sensor import RemainingFuelSensor
from custom_components.generac.sensor import RunTimeSensor
from custom_components.generac.sensor import sensors
from custom_components.generac.sensor import SerialNumberSensor
from custom_components.generac.sensor import SignalStrengthSensor
from custom_components.generac.sensor import StatusLabelSensor
from custom_components.generac.sensor import StatusSensor
from custom_components.generac.sensor import StatusTextSensor
from custom_components.generac.sensor import WarrantyExpirationSensor
from custom_components.generac.sensor import WifiNameSensor
from custom_components.generac.sensor import WifiStationStatusSensor
from custom_components.generac.utils import get_active_error_code
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.components.sensor.const import SensorStateClass
from homeassistant.const import EntityCategory
from homeassistant.const import UnitOfPower
from homeassistant.const import UnitOfTemperature
from homeassistant.const import UnitOfTime
from homeassistant.const import UnitOfVolume


def get_mock_item(
    device_type: int,
    status: int,
    prop_status: str = None,
    run_time: int = 0,
    protection_time: int = 0,
    activation_date: str = None,
    last_seen: str = None,
    connection_time: str = None,
    battery_voltage: float = 0.0,
    device_type_str: str = None,
    dealer_email: str = None,
    dealer_name: str = None,
    dealer_phone: str = None,
    address: str = None,
    status_text: str = None,
    status_label: str = None,
    serial_number: str = None,
    model_number: str = None,
    device_ssid: str = None,
    panel_id: str = None,
    signal_strength: str = None,
    capacity: int = 0,
    fuel_level: int = 0,
    fuel_type: str = None,
    orientation: str = None,
    last_reading_date: str = None,
    battery_level: int = 0,
    outdoor_temperature: float = None,
    outdoor_temperature_unit: str = None,
    outdoor_temperature_unit_type: int = None,
    weather_icon_code: int = None,
) -> Item:
    """Return a mock Item object."""
    return Item(
        apparatus=Apparatus(
            type=device_type,
            serialNumber=serial_number,
            modelNumber=model_number,
            panelId=panel_id,
            localizedAddress=address,
            preferredDealerName=dealer_name,
            preferredDealerEmail=dealer_email,
            preferredDealerPhone=dealer_phone,
        ),
        apparatusDetail=ApparatusDetail(
            apparatusStatus=status,
            properties=[
                MagicMock(type=71, value=run_time),
                MagicMock(type=32, value=protection_time),
                MagicMock(type=70, value=battery_voltage),
            ],
            activationDate=activation_date,
            lastSeen=last_seen,
            connectionTimestamp=connection_time,
            deviceType=device_type_str,
            statusText=status_text,
            statusLabel=status_label,
            deviceSsid=device_ssid,
            tuProperties=[
                MagicMock(type=1, value=capacity),
                MagicMock(type=9, value=fuel_level),
                MagicMock(type=0, value=fuel_type),
                MagicMock(type=2, value=orientation),
                MagicMock(type=11, value=last_reading_date),
                MagicMock(type=17, value=battery_level),
            ],
            weather=(
                Weather(
                    temperature=Weather.Temperature(
                        value=outdoor_temperature,
                        unit=outdoor_temperature_unit,
                        unitType=outdoor_temperature_unit_type,
                    ),
                    iconCode=weather_icon_code,
                )
                if outdoor_temperature is not None
                else None
            ),
        ),
    )


async def test_status_sensor(hass):
    """Test the status sensor."""
    coordinator = MagicMock()
    entry = MagicMock()

    # Test generator status
    item = get_mock_item(DEVICE_TYPE_GENERATOR, 1)
    sensor = StatusSensor(coordinator, entry, "12345", item)
    assert sensor.native_value == "ready"
    assert sensor.translation_key == "status"
    assert sensor.device_class == "enum"
    assert sensor.icon == "mdi:power"

    # Test propane monitor status
    item = get_mock_item(DEVICE_TYPE_PROPANE_MONITOR, 1, "Online")
    item.apparatus.properties = [MagicMock(type=3, value=MagicMock(status="Online"))]
    sensor = StatusSensor(coordinator, entry, "12345", item)
    assert sensor.native_value == "online"


async def test_generator_sensors(hass):
    """Test the generator sensors."""
    coordinator = MagicMock()
    entry = MagicMock()
    item = get_mock_item(
        DEVICE_TYPE_GENERATOR,
        1,
        run_time=123,
        protection_time=456,
        activation_date="2022-01-01T00:00:00Z",
        last_seen="2022-01-02T00:00:00Z",
        connection_time="2022-01-03T00:00:00Z",
        battery_voltage=12.3,
        device_type_str="wifi",
        dealer_email="test@example.com",
        dealer_name="Test Dealer",
        dealer_phone="123-456-7890",
        address="123 Main St",
        status_text="Ready",
        status_label="Ready",
        serial_number="1234567890",
        model_number="G12345",
        device_ssid="TestSSID",
        panel_id="P12345",
        signal_strength="100%",
        outdoor_temperature=72.0,
        outdoor_temperature_unit="F",
    )
    item.apparatus.properties = [
        MagicMock(type=3, value=MagicMock(signalStrength="100%"))
    ]

    sensor = RunTimeSensor(coordinator, entry, "12345", item)
    assert sensor.native_value == 123

    sensor = ProtectionTimeSensor(coordinator, entry, "12345", item)
    assert sensor.native_value == 456

    sensor = ActivationDateSensor(coordinator, entry, "12345", item)
    assert sensor.native_value.isoformat() == "2022-01-01T00:00:00+00:00"

    sensor = LastSeenSensor(coordinator, entry, "12345", item)
    assert sensor.native_value.isoformat() == "2022-01-02T00:00:00+00:00"

    sensor = ConnectionTimeSensor(coordinator, entry, "12345", item)
    assert sensor.native_value.isoformat() == "2022-01-03T00:00:00+00:00"

    sensor = BatteryVoltageSensor(coordinator, entry, "12345", item)
    assert sensor.native_value == 12.3

    sensor = DeviceTypeSensor(coordinator, entry, "12345", item)
    assert sensor.native_value == "wifi"

    sensor = DealerEmailSensor(coordinator, entry, "12345", item)
    assert sensor.native_value == "test@example.com"

    sensor = DealerNameSensor(coordinator, entry, "12345", item)
    assert sensor.native_value == "Test Dealer"

    sensor = DealerPhoneSensor(coordinator, entry, "12345", item)
    assert sensor.native_value == "123-456-7890"

    sensor = AddressSensor(coordinator, entry, "12345", item)
    assert sensor.native_value == "123 Main St"

    sensor = StatusTextSensor(coordinator, entry, "12345", item)
    assert sensor.native_value == "Ready"

    sensor = StatusLabelSensor(coordinator, entry, "12345", item)
    assert sensor.native_value == "Ready"

    sensor = SerialNumberSensor(coordinator, entry, "12345", item)
    assert sensor.native_value == "1234567890"

    sensor = ModelNumberSensor(coordinator, entry, "12345", item)
    assert sensor.native_value == "G12345"

    sensor = DeviceSsidSensor(coordinator, entry, "12345", item)
    assert sensor.native_value == "TestSSID"

    sensor = PanelIDSensor(coordinator, entry, "12345", item)
    assert sensor.native_value == "P12345"

    sensor = SignalStrengthSensor(coordinator, entry, "12345", item)
    assert sensor.native_value == 100.0

    sensor = OutdoorTemperatureSensor(coordinator, entry, "12345", item)
    assert sensor.native_value == 72.0
    assert sensor.native_unit_of_measurement == "°F"


async def test_propane_monitor_sensors(hass):
    """Test the propane monitor sensors."""
    coordinator = MagicMock()
    entry = MagicMock()
    item = get_mock_item(
        DEVICE_TYPE_PROPANE_MONITOR,
        1,
        capacity=100,
        fuel_level=50,
        fuel_type="Propane",
        orientation="Vertical",
        last_reading_date="2022-01-01T00:00:00Z",
        battery_level=75,
        address="456 Oak Ave",
        device_type_str="lte-tankutility-v2",
    )

    sensor = CapacitySensor(coordinator, entry, "12345", item)
    assert sensor.native_value == 100

    sensor = FuelLevelSensor(coordinator, entry, "12345", item)
    assert sensor.native_value == 50
    assert sensor.device_class is None
    assert sensor.icon == "mdi:propane-tank"
    assert sensor.native_unit_of_measurement == "%"

    sensor = FuelTypeSensor(coordinator, entry, "12345", item)
    assert sensor.native_value == "propane"

    sensor = OrientationSensor(coordinator, entry, "12345", item)
    assert sensor.native_value == "Vertical"

    sensor = LastReadingDateSensor(coordinator, entry, "12345", item)
    assert sensor.native_value.isoformat() == "2022-01-01T00:00:00+00:00"

    sensor = BatteryLevelSensor(coordinator, entry, "12345", item)
    assert sensor.native_value == 75

    sensor = AddressSensor(coordinator, entry, "12345", item)
    assert sensor.native_value == "456 Oak Ave"

    sensor = DeviceTypeSensor(coordinator, entry, "12345", item)
    assert sensor.native_value == "lte_tankutility_v2"


async def test_safe_float_handles_none_and_invalid(hass):
    """Bad sensor values (None, 'N/A', non-numeric) yield None instead of crashing."""
    coordinator = MagicMock()
    entry = MagicMock()
    item = get_mock_item(DEVICE_TYPE_GENERATOR, 1)
    item.apparatusDetail.properties = [
        MagicMock(type=71, value=None),
        MagicMock(type=32, value="N/A"),
        MagicMock(type=70, value="not-a-number"),
    ]

    assert RunTimeSensor(coordinator, entry, "12345", item).native_value is None
    assert ProtectionTimeSensor(coordinator, entry, "12345", item).native_value is None
    assert BatteryVoltageSensor(coordinator, entry, "12345", item).native_value is None


def _with_apparatus_value(item: Item, **fields) -> Item:
    item.apparatus.properties = [
        Apparatus.Property(name="x", value=[], type=1),
        Apparatus.Property(name="y", value="text", type=2),
        Apparatus.Property(
            name="z",
            value=Apparatus.Property.Value(
                type=3,
                status=None,
                isLegacy=None,
                isRunning=None,
                deviceId=None,
                deviceType=None,
                signalStrength=fields.get("signalStrength"),
                batteryLevel=fields.get("batteryLevel"),
            ),
            type=3,
        ),
    ]
    return item


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("75%", 75.0), (" 75 % ", 75.0), ("75", 75.0), (75, 75.0), ("N/A", None)],
)
async def test_percentage_sensors_are_numeric(hass, raw, expected):
    """Signal strength / device battery parse "NN%" strings into numbers."""
    item = _with_apparatus_value(
        get_mock_item(DEVICE_TYPE_GENERATOR, 1), signalStrength=raw, batteryLevel=raw
    )
    signal = SignalStrengthSensor(MagicMock(), MagicMock(), "12345", item)
    battery = DeviceBatteryLevelSensor(MagicMock(), MagicMock(), "12345", item)
    assert signal.native_value == expected
    assert battery.native_value == expected
    assert signal.native_unit_of_measurement == "%"
    assert signal.state_class == "measurement"
    assert battery.device_class == "battery"


@pytest.mark.parametrize(
    "properties",
    [
        None,
        [],
        [Apparatus.Property(name="x", value=None, type=3)],
        [Apparatus.Property(name="x", value=["unexpected"], type=3)],
        [Apparatus.Property(name="x", value=42, type=3)],
    ],
)
async def test_percentage_sensors_tolerate_missing_or_malformed(hass, properties):
    """Missing or unexpectedly typed property payloads report unknown."""
    item = get_mock_item(DEVICE_TYPE_GENERATOR, 1)
    item.apparatus.properties = properties
    assert (
        SignalStrengthSensor(MagicMock(), MagicMock(), "1", item).native_value is None
    )
    assert (
        DeviceBatteryLevelSensor(MagicMock(), MagicMock(), "1", item).native_value
        is None
    )


async def test_exercise_duration_sensor(hass):
    """Detail property 95 is exposed as an exercise duration in minutes."""
    item = get_mock_item(DEVICE_TYPE_GENERATOR, 1)
    item.apparatusDetail.properties = [MagicMock(type=95, value="12")]
    sensor = ExerciseMinutesSensor(MagicMock(), MagicMock(), "12345", item)
    assert sensor.native_value == 12.0
    assert sensor.native_unit_of_measurement == "min"
    assert sensor.translation_key == "exercise_minutes"

    item.apparatusDetail.properties = [MagicMock(type=95, value={"bad": 1})]
    assert sensor.native_value is None


async def test_fuel_level_percentage_is_numeric(hass):
    """Propane fuel level strings like "45%" no longer break the sensor state."""
    item = get_mock_item(DEVICE_TYPE_PROPANE_MONITOR, 1, fuel_level="45%")
    assert FuelLevelSensor(MagicMock(), MagicMock(), "1", item).native_value == 45.0


def test_sensor_selection_generator():
    """Generators always keep signal strength; optional sensors follow the data."""
    item = get_mock_item(DEVICE_TYPE_GENERATOR, 1)
    item.apparatus.properties = None
    selected = sensors(item)
    assert SignalStrengthSensor in selected
    assert ErrorCodeSensor in selected
    assert DeviceBatteryLevelSensor not in selected
    assert ExerciseMinutesSensor not in selected
    assert FuelLevelSensor not in selected

    item = _with_apparatus_value(item, signalStrength="70%", batteryLevel="90")
    item.apparatusDetail.properties.append(MagicMock(type=95, value=15))
    selected = sensors(item)
    assert selected.count(SignalStrengthSensor) == 1
    assert ErrorCodeSensor in selected
    assert DeviceBatteryLevelSensor in selected
    assert ExerciseMinutesSensor in selected
    assert FuelLevelSensor not in selected

    # Diesel / fuel-reporting generator gets FuelLevelSensor, not propane-only sensors.
    for raw_fuel in ("73", "0", 0):
        diesel = get_mock_item(DEVICE_TYPE_GENERATOR, 1)
        diesel.apparatusDetail.properties.append(MagicMock(type=74, value=raw_fuel))
        diesel_selected = sensors(diesel)
        assert FuelLevelSensor in diesel_selected
        for propane_only in (
            CapacitySensor,
            RemainingFuelSensor,
            EstimatedRuntimeSensor,
            FuelTypeSensor,
            OrientationSensor,
        ):
            assert propane_only not in diesel_selected


def test_sensor_selection_propane_monitor():
    """Propane monitors gain signal/battery sensors only when reported."""
    item = get_mock_item(DEVICE_TYPE_PROPANE_MONITOR, 1)
    item.apparatusDetail.properties = None
    assert SignalStrengthSensor not in sensors(item)
    assert DeviceBatteryLevelSensor not in sensors(item)
    assert RemainingFuelSensor in sensors(item)
    assert EstimatedRuntimeSensor in sensors(item)
    assert ErrorCodeSensor not in sensors(item)

    item = _with_apparatus_value(item, signalStrength="60", batteryLevel="80%")
    item.apparatusDetail.properties = [MagicMock(type=74, value="73")]
    selected = sensors(item)
    assert SignalStrengthSensor in selected
    assert DeviceBatteryLevelSensor in selected
    assert ExerciseMinutesSensor not in selected
    assert BatteryLevelSensor in selected
    assert selected.count(FuelLevelSensor) == 1
    assert RemainingFuelSensor in selected
    assert EstimatedRuntimeSensor in selected


def test_friendly_names_and_stable_unique_ids():
    """Entities use translation_key and keep the historical unique_id suffix."""
    entry = MagicMock()
    entry.entry_id = "entry"
    item = get_mock_item(DEVICE_TYPE_PROPANE_MONITOR, 1)
    cases = {
        LastReadingDateSensor: "last_reading",
        DeviceSsidSensor: "device_ssid",
        PanelIDSensor: "panel_id",
        RunTimeSensor: "run_time",
        DeviceBatteryLevelSensor: "device_battery_level",
        ErrorCodeSensor: "error_code",
        RemainingFuelSensor: "remaining_fuel",
        EstimatedRuntimeSensor: "estimated_runtime",
    }
    for cls, suffix in cases.items():
        sensor = cls(MagicMock(), entry, "9", item)
        assert sensor.has_entity_name is True
        assert sensor.translation_key == suffix
        assert sensor.unique_id == f"entry_9_generac_9_{suffix}"


async def test_hours_until_service_sensor(hass):
    """HoursUntilServiceSensor reports remaining hours and selection is generator-only."""
    coordinator = MagicMock()
    coordinator.hours_until_service.return_value = 72.5
    coordinator.hours_since_service.return_value = 27.5
    entry = MagicMock()
    entry.entry_id = "entry"

    gen = get_mock_item(DEVICE_TYPE_GENERATOR, 1)
    propane = get_mock_item(DEVICE_TYPE_PROPANE_MONITOR, 1)
    assert HoursUntilServiceSensor in sensors(gen)
    assert HoursUntilServiceSensor not in sensors(propane)

    sensor = HoursUntilServiceSensor(coordinator, entry, "12345", gen)
    assert sensor.entity_key == "hours_until_service"
    assert sensor.translation_key == "hours_until_service"
    assert sensor.device_class == "duration"
    assert sensor.native_unit_of_measurement == "h"
    assert sensor.state_class == "measurement"
    assert sensor.icon == "mdi:wrench-clock"
    assert sensor.native_value == 72.5
    assert sensor.extra_state_attributes["hours_since_service"] == 27.5


def test_long_term_statistics_state_classes_and_capacity():
    """LTS sensors expose expected state_class, unit, and device_class."""
    entry = MagicMock()
    item = get_mock_item(
        DEVICE_TYPE_GENERATOR,
        1,
        outdoor_temperature=68.5,
        outdoor_temperature_unit="F",
    )
    item.apparatusDetail.properties.append(MagicMock(type=95, value=10))
    diesel = get_mock_item(DEVICE_TYPE_GENERATOR, 1)
    diesel.apparatusDetail.properties.append(MagicMock(type=74, value="73"))
    propane = get_mock_item(
        DEVICE_TYPE_PROPANE_MONITOR, 1, capacity="500", fuel_level=40
    )

    assert (
        RunTimeSensor(MagicMock(), entry, "1", item).state_class
        == SensorStateClass.TOTAL_INCREASING
    )
    assert (
        ProtectionTimeSensor(MagicMock(), entry, "1", item).state_class
        == SensorStateClass.TOTAL_INCREASING
    )

    measurement_cases = [
        (BatteryVoltageSensor, item),
        (ExerciseMinutesSensor, item),
        (FuelLevelSensor, diesel),
        (OutdoorTemperatureSensor, item),
        (SignalStrengthSensor, item),
        (DeviceBatteryLevelSensor, item),
        (CapacitySensor, propane),
        (FuelLevelSensor, propane),
        (RemainingFuelSensor, propane),
        (EstimatedRuntimeSensor, propane),
    ]
    for cls, dev_item in measurement_cases:
        entity = cls(MagicMock(), entry, "1", dev_item)
        assert entity.state_class == SensorStateClass.MEASUREMENT, cls.__name__

    cap = CapacitySensor(MagicMock(), entry, "1", propane)
    assert cap.device_class == SensorDeviceClass.VOLUME_STORAGE
    assert cap.native_unit_of_measurement == UnitOfVolume.GALLONS
    assert cap.native_value == 500.0

    propane_bad = get_mock_item(DEVICE_TYPE_PROPANE_MONITOR, 1, capacity="bad")
    assert CapacitySensor(MagicMock(), entry, "1", propane_bad).native_value is None
    propane_none = get_mock_item(DEVICE_TYPE_PROPANE_MONITOR, 1, capacity=None)
    assert CapacitySensor(MagicMock(), entry, "1", propane_none).native_value is None


def test_entity_categories_diagnostic_vs_primary():
    """Static metadata sensors are diagnostic; operational sensors remain primary."""
    entry = MagicMock()
    item = get_mock_item(DEVICE_TYPE_GENERATOR, 1, outdoor_temperature=70.0)

    diagnostic_classes = [
        DeviceTypeSensor,
        ActivationDateSensor,
        LastSeenSensor,
        ConnectionTimeSensor,
        SerialNumberSensor,
        ModelNumberSensor,
        DeviceSsidSensor,
        AddressSensor,
        DealerNameSensor,
        DealerEmailSensor,
        DealerPhoneSensor,
        PanelIDSensor,
        FuelTypeSensor,
        OrientationSensor,
        SignalStrengthSensor,
    ]
    for cls in diagnostic_classes:
        entity = cls(MagicMock(), entry, "1", item)
        assert entity.entity_category == EntityCategory.DIAGNOSTIC, cls.__name__

    primary_classes = [
        StatusSensor,
        StatusLabelSensor,
        StatusTextSensor,
        ErrorCodeSensor,
        RunTimeSensor,
        ProtectionTimeSensor,
        BatteryVoltageSensor,
        ExerciseMinutesSensor,
        OutdoorTemperatureSensor,
        CapacitySensor,
        FuelLevelSensor,
        RemainingFuelSensor,
        EstimatedRuntimeSensor,
        BatteryLevelSensor,
        LastReadingDateSensor,
        DeviceBatteryLevelSensor,
        HoursUntilServiceSensor,
    ]
    for cls in primary_classes:
        entity = cls(MagicMock(), entry, "1", item)
        assert entity.entity_category is None, cls.__name__


def test_remaining_fuel_and_estimated_runtime():
    """Propane remaining gallons and runtime handle options and edge cases."""
    entry = MagicMock()  # entry.options is a MagicMock (non-Mapping) -> default 2.2
    item = get_mock_item(DEVICE_TYPE_PROPANE_MONITOR, 1, capacity=500, fuel_level="45%")

    rem = RemainingFuelSensor(MagicMock(), entry, "1", item)
    assert rem.device_class == SensorDeviceClass.VOLUME_STORAGE
    assert rem.native_unit_of_measurement == UnitOfVolume.GALLONS
    assert rem.state_class == SensorStateClass.MEASUREMENT
    assert rem.suggested_display_precision == 1
    assert rem.icon == "mdi:propane-tank-outline"
    assert rem.native_value == 225.0

    est = EstimatedRuntimeSensor(MagicMock(), entry, "1", item)
    assert est.device_class == SensorDeviceClass.DURATION
    assert est.native_unit_of_measurement == UnitOfTime.HOURS
    assert est.state_class == SensorStateClass.MEASUREMENT
    assert est.suggested_display_precision == 1
    assert est.icon == "mdi:timer-sand"
    assert est.native_value == 102.3

    # MappingProxyType and dict override
    entry.options = MappingProxyType({CONF_FUEL_BURN_RATE: 3.0})
    assert est.native_value == 75.0

    # Zero / negative / malformed / bool options fall back to 2.2
    for invalid_opt in (0, -2.5, "invalid", True, float("nan"), None):
        entry.options = {CONF_FUEL_BURN_RATE: invalid_opt}
        assert est.native_value == 102.3

    # Zero fuel level still produces 0.0 gal and 0.0 h when capacity > 0
    empty_tank = get_mock_item(
        DEVICE_TYPE_PROPANE_MONITOR, 1, capacity=500, fuel_level=0
    )
    assert RemainingFuelSensor(MagicMock(), entry, "1", empty_tank).native_value == 0.0
    assert (
        EstimatedRuntimeSensor(MagicMock(), entry, "1", empty_tank).native_value == 0.0
    )

    # Invalid/missing capacity or fuel level returns None
    for cap, lvl in [
        (0, 50),
        (-100, 50),
        (None, 50),
        ("N/A", 50),
        (500, None),
        (500, -1),
        (500, "bad"),
        (500, True),
        (500, float("inf")),
    ]:
        bad_item = get_mock_item(
            DEVICE_TYPE_PROPANE_MONITOR, 1, capacity=cap, fuel_level=lvl
        )
        assert (
            RemainingFuelSensor(MagicMock(), entry, "1", bad_item).native_value is None
        )
        assert (
            EstimatedRuntimeSensor(MagicMock(), entry, "1", bad_item).native_value
            is None
        )

    # Missing tuProperties returns None
    item.apparatusDetail.tuProperties = None
    assert rem.native_value is None
    assert est.native_value is None


def test_error_code_sensor():
    """ErrorCodeSensor filters run-log codes (40-46) and healthy-state stale codes."""
    entry = MagicMock()
    item = get_mock_item(DEVICE_TYPE_GENERATOR, 5)
    sensor = ErrorCodeSensor(MagicMock(), entry, "1", item)
    assert sensor.icon == "mdi:alert-octagon-outline"
    assert sensor.native_value is None
    assert set(sensor.extra_state_attributes) == {"attribution", "id", "integration"}

    # Active fault/warning/comm-issue states report stripped codes (incl. 0, 47, 4xxx).
    for fault_status in (4, 5, 6):
        item.apparatusDetail.apparatusStatus = fault_status
        item.apparatusDetail.showWarning = False
        for raw, expected in (
            ("  E1505  ", "E1505"),
            ("1505", "1505"),
            ("2800", "2800"),
            ("0", "0"),
            ("47", "47"),
            ("4201", "4201"),
            ("4603", "4603"),
            ("E4201", "E4201"),
            ("UNKNOWN_CODE", "UNKNOWN_CODE"),
        ):
            item.apparatusDetail.eCodeLabel = raw
            assert sensor.native_value == expected

    # Active showWarning surfaces real codes even during Ready/Running/Exercising.
    for healthy_status in (1, 2, 3):
        item.apparatusDetail.apparatusStatus = healthy_status
        item.apparatusDetail.showWarning = True
        for raw, expected in (("2770", "2770"), ("  E2750  ", "E2750")):
            item.apparatusDetail.eCodeLabel = raw
            assert sensor.native_value == expected

    # Unknown, omitted, or future unmapped statuses fail open for real fault codes.
    item.apparatusDetail.showWarning = False
    for unknown_status in (7, None, 99):
        item.apparatusDetail.apparatusStatus = unknown_status
        item.apparatusDetail.eCodeLabel = "E1505"
        assert sensor.native_value == "E1505"

    # Healthy operational states without showWarning suppress lingering/stale codes
    # (including when hasMaintenanceAlert is True on its own).
    for healthy_status in (1, 2, 3):
        item.apparatusDetail.apparatusStatus = healthy_status
        for show_warning in (False, None):
            item.apparatusDetail.showWarning = show_warning
            for maint_alert in (False, True):
                item.apparatusDetail.hasMaintenanceAlert = maint_alert
                for code in ("E1505", "2800", "42", "46", "47", "0"):
                    item.apparatusDetail.eCodeLabel = code
                    assert sensor.native_value is None

    # Non-fault Start/Stop Run Log event codes (40-46) are suppressed in ALL states.
    run_log_variants = (
        "40",
        "41",
        "42",
        "43",
        "44",
        "45",
        "46",
        " 42 ",
        "042",
        "0046",
        "E42",
        "e46",
    )
    for status in (1, 2, 3, 4, 5, 6, 7, None):
        item.apparatusDetail.apparatusStatus = status
        item.apparatusDetail.showWarning = True
        item.apparatusDetail.hasMaintenanceAlert = True
        for raw in run_log_variants:
            item.apparatusDetail.eCodeLabel = raw
            assert sensor.native_value is None

    # Empty, whitespace-only, None, and non-string eCodeLabel return None.
    item.apparatusDetail.apparatusStatus = 5
    for empty_val in ("", "   ", None, 123):
        item.apparatusDetail.eCodeLabel = empty_val
        assert sensor.native_value is None

    # Direct helper None-detail guard and unchanged extra_state_attributes.
    assert get_active_error_code(None) is None
    assert set(sensor.extra_state_attributes) == {"attribution", "id", "integration"}


def test_missing_properties_return_none_while_explicit_zero_preserved():
    """Missing properties/weather return None to avoid LTS spikes, while explicit 0 is kept."""
    entry = MagicMock()

    # Empty/missing properties on generator & propane monitor must return None
    missing_gen = Item(
        apparatus=Apparatus(apparatusId=1, type=DEVICE_TYPE_GENERATOR),
        apparatusDetail=ApparatusDetail(apparatusId=1, properties=None, weather=None),
    )
    assert RunTimeSensor(MagicMock(), entry, "1", missing_gen).native_value is None
    assert (
        ProtectionTimeSensor(MagicMock(), entry, "1", missing_gen).native_value is None
    )
    assert (
        BatteryVoltageSensor(MagicMock(), entry, "1", missing_gen).native_value is None
    )
    assert (
        OutdoorTemperatureSensor(MagicMock(), entry, "1", missing_gen).native_value
        is None
    )

    missing_gen_empty_props = Item(
        apparatus=Apparatus(apparatusId=1, type=DEVICE_TYPE_GENERATOR),
        apparatusDetail=ApparatusDetail(
            apparatusId=1,
            properties=[],
            weather=Weather(
                temperature=Weather.Temperature(value=None, unit="F", unitType=1),
                iconCode=1,
            ),
        ),
    )
    assert (
        RunTimeSensor(MagicMock(), entry, "1", missing_gen_empty_props).native_value
        is None
    )
    assert (
        ProtectionTimeSensor(
            MagicMock(), entry, "1", missing_gen_empty_props
        ).native_value
        is None
    )
    assert (
        BatteryVoltageSensor(
            MagicMock(), entry, "1", missing_gen_empty_props
        ).native_value
        is None
    )
    assert (
        OutdoorTemperatureSensor(
            MagicMock(), entry, "1", missing_gen_empty_props
        ).native_value
        is None
    )

    missing_prop = Item(
        apparatus=Apparatus(apparatusId=2, type=DEVICE_TYPE_PROPANE_MONITOR),
        apparatusDetail=ApparatusDetail(apparatusId=2, tuProperties=None),
    )
    assert CapacitySensor(MagicMock(), entry, "2", missing_prop).native_value is None

    # Explicit 0 values from the API must still be preserved as 0.0
    zero_gen = get_mock_item(
        DEVICE_TYPE_GENERATOR,
        1,
        run_time=0,
        protection_time=0,
        battery_voltage=0.0,
        outdoor_temperature=0.0,
        outdoor_temperature_unit="C",
    )
    assert RunTimeSensor(MagicMock(), entry, "1", zero_gen).native_value == 0.0
    assert ProtectionTimeSensor(MagicMock(), entry, "1", zero_gen).native_value == 0.0
    assert BatteryVoltageSensor(MagicMock(), entry, "1", zero_gen).native_value == 0.0
    assert (
        OutdoorTemperatureSensor(MagicMock(), entry, "1", zero_gen).native_value == 0.0
    )

    zero_prop = get_mock_item(DEVICE_TYPE_PROPANE_MONITOR, 1, capacity=0)
    assert CapacitySensor(MagicMock(), entry, "2", zero_prop).native_value == 0.0


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("73", 73.0),
        ("73%", 73.0),
        (" 73 % ", 73.0),
        (73, 73.0),
        (73.5, 73.5),
        ("0", 0.0),
        (0, 0.0),
        (100, 100.0),
    ],
)
async def test_generator_fuel_level_sensor(hass, raw, expected):
    """Fuel-reporting generators expose detail property 74 as a percentage sensor."""
    entry = MagicMock()
    entry.entry_id = "entry"
    item = get_mock_item(DEVICE_TYPE_GENERATOR, 1, fuel_level=45)
    item.apparatusDetail.properties.append(MagicMock(type=74, value=raw))

    sensor = FuelLevelSensor(MagicMock(), entry, "12345", item)
    assert sensor.native_value == expected
    assert sensor.native_unit_of_measurement == "%"
    assert sensor.device_class is None
    assert sensor.state_class == SensorStateClass.MEASUREMENT
    assert sensor.entity_category is None
    assert sensor.icon == "mdi:fuel"
    assert sensor.translation_key == "fuel_level"
    assert sensor.unique_id == "entry_12345_generac_12345_fuel_level"

    # Propane monitors read tuProperties type 9 and ignore detail property 74.
    propane = get_mock_item(DEVICE_TYPE_PROPANE_MONITOR, 1, fuel_level="45%")
    propane.apparatusDetail.properties = [MagicMock(type=74, value=raw)]
    propane_sensor = FuelLevelSensor(MagicMock(), entry, "67890", propane)
    assert propane_sensor.native_value == 45.0
    assert propane_sensor.icon == "mdi:propane-tank"


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        "--",
        "N/A",
        "-1",
        -5,
        101,
        255,
        True,
        float("nan"),
        float("inf"),
        {"bad": 1},
    ],
)
async def test_generator_fuel_level_invalid_and_sentinel_values(hass, raw):
    """Invalid, non-numeric, or out-of-range property 74 values are ignored."""
    entry = MagicMock()
    item = get_mock_item(DEVICE_TYPE_GENERATOR, 1, fuel_level=50)
    item.apparatusDetail.properties.append(MagicMock(type=74, value=raw))

    assert FuelLevelSensor(MagicMock(), entry, "12345", item).native_value is None
    assert FuelLevelSensor not in sensors(item)


async def test_generator_fuel_level_missing_or_empty_properties(hass):
    """Missing or empty detail properties yield None and omit generator FuelLevelSensor."""
    entry = MagicMock()
    for props in (None, []):
        item = Item(
            apparatus=Apparatus(apparatusId=1, type=DEVICE_TYPE_GENERATOR),
            apparatusDetail=ApparatusDetail(
                apparatusId=1,
                properties=props,
                tuProperties=[MagicMock(type=9, value="45%")],
            ),
        )
        assert FuelLevelSensor(MagicMock(), entry, "1", item).native_value is None
        assert FuelLevelSensor not in sensors(item)


async def test_fuel_level_icon_and_value_preserve_device_type_when_item_empty(hass):
    """Transient empty/missing apparatus.type preserves icon and never falls through."""
    from custom_components.generac.entity import _EMPTY_ITEM

    entry = MagicMock()
    diesel = get_mock_item(DEVICE_TYPE_GENERATOR, 1)
    diesel.apparatusDetail.properties.append(MagicMock(type=74, value="73"))
    gen_sensor = FuelLevelSensor(MagicMock(), entry, "12345", diesel)
    assert gen_sensor.icon == "mdi:fuel"
    assert gen_sensor.native_value == 73.0

    # Coordinator fallback to _EMPTY_ITEM keeps generator icon and returns None.
    gen_sensor.item = _EMPTY_ITEM
    assert gen_sensor.icon == "mdi:fuel"
    assert gen_sensor.native_value is None

    # Transient apparatus.type=None with populated tuProperties must NOT leak propane data.
    gen_sensor.item = Item(
        apparatus=Apparatus(apparatusId=12345, type=None),
        apparatusDetail=ApparatusDetail(
            apparatusId=12345,
            properties=[],
            tuProperties=[MagicMock(type=9, value="45%")],
        ),
    )
    assert gen_sensor.icon == "mdi:fuel"
    assert gen_sensor.native_value is None

    # Propane monitor fallback to _EMPTY_ITEM keeps propane icon and returns None.
    propane = get_mock_item(DEVICE_TYPE_PROPANE_MONITOR, 1, fuel_level=50)
    propane_sensor = FuelLevelSensor(MagicMock(), entry, "67890", propane)
    assert propane_sensor.icon == "mdi:propane-tank"
    assert propane_sensor.native_value == 50.0
    propane_sensor.item = _EMPTY_ITEM
    assert propane_sensor.icon == "mdi:propane-tank"
    assert propane_sensor.native_value is None


async def test_sensor_async_setup_entry(hass):
    """async_setup_entry registers all applicable sensors for each coordinator item."""
    coordinator = MagicMock()
    coordinator.data = {
        "1": get_mock_item(
            DEVICE_TYPE_GENERATOR,
            1,
            outdoor_temperature=70.0,
            outdoor_temperature_unit="F",
        )
    }
    entry = MagicMock()
    entry.entry_id = "entry1"
    hass.data[DOMAIN] = {"entry1": coordinator}

    added = []
    await async_setup_entry(hass, entry, added.extend)

    added_types = {type(entity) for entity in added}
    assert StatusSensor in added_types
    assert OutdoorTemperatureSensor in added_types


def test_sensors_unknown_device_type_returns_empty():
    """Unknown apparatus types without optional properties yield an empty sensor list."""
    unknown = Item(apparatus=Apparatus(type=99), apparatusDetail=ApparatusDetail())
    assert sensors(unknown) == []


def test_format_timestamp_with_microseconds():
    """Timestamps containing fractional seconds parse cleanly."""
    ts = format_timestamp("2026-01-01T12:34:56.123456+00:00")
    assert ts.isoformat() == "2026-01-01T12:34:56.123456+00:00"


@pytest.mark.parametrize(
    ("status_code", "expected"),
    [
        (ApparatusStatus.UNKNOWN, None),
        (ApparatusStatus.READY, "ready"),
        (ApparatusStatus.RUNNING, "running"),
        (ApparatusStatus.EXERCISING, "exercising"),
        (ApparatusStatus.WARNING, "warning"),
        (ApparatusStatus.FAULT, "fault"),
        (ApparatusStatus.COMMS_ISSUE, "communication_issue"),
        (ApparatusStatus.DISCONNECTED, "disconnected"),
        (ApparatusStatus.SWITCHED_OFF, "switched_off"),
        (ApparatusStatus.SERVICE_MODE, "service_mode"),
        (None, None),
        (99, None),
    ],
)
def test_status_sensor_generator_codes(status_code, expected):
    """StatusSensor maps every Mobile Link ApparatusStatus code accurately."""
    coordinator = MagicMock()
    entry = MagicMock()
    gen = get_mock_item(DEVICE_TYPE_GENERATOR, status_code)
    sensor = StatusSensor(coordinator, entry, "12345", gen)
    assert sensor.native_value == expected
    if expected is not None:
        assert sensor.native_value in sensor.options


def test_status_sensor_edge_cases():
    """StatusSensor handles None/out-of-range generator statuses and missing propane prop 3."""
    coordinator = MagicMock()
    entry = MagicMock()

    for bad_status in (None, 0, 99):
        gen = get_mock_item(DEVICE_TYPE_GENERATOR, bad_status)
        assert StatusSensor(coordinator, entry, "12345", gen).native_value is None

    propane = get_mock_item(DEVICE_TYPE_PROPANE_MONITOR, 1)
    propane.apparatus.properties = None
    assert StatusSensor(coordinator, entry, "67890", propane).native_value is None

    propane.apparatus.properties = [
        MagicMock(type=3, value=MagicMock(status="Communication  Issue"))
    ]
    assert (
        StatusSensor(coordinator, entry, "67890", propane).native_value
        == "communication_issue"
    )

    propane.apparatus.properties = [
        MagicMock(type=3, value=MagicMock(status="Communication-Issue"))
    ]
    assert (
        StatusSensor(coordinator, entry, "67890", propane).native_value
        == "communication_issue"
    )

    propane.apparatus.properties = [
        MagicMock(type=3, value=MagicMock(status="UnexpectedStatus"))
    ]
    assert StatusSensor(coordinator, entry, "67890", propane).native_value is None


@pytest.mark.parametrize(
    ("raw_device_type", "expected"),
    [
        ("wifi", "wifi"),
        (" WiFi ", "wifi"),
        ("eth", "ethernet"),
        ("ETH", "ethernet"),
        ("lte", "mobile_data"),
        ("cdma", "mobile_data"),
        ("lte-tankutility-v2", "lte_tankutility_v2"),
        ("satellite", None),
        (None, None),
    ],
)
def test_device_type_sensor_variants(raw_device_type, expected):
    """DeviceTypeSensor maps every known transport string and returns None otherwise."""
    item = get_mock_item(DEVICE_TYPE_GENERATOR, 1, device_type_str=raw_device_type)
    sensor = DeviceTypeSensor(MagicMock(), MagicMock(), "12345", item)
    assert sensor.native_value == expected
    if expected is not None:
        assert sensor.native_value in sensor.options


@pytest.mark.parametrize(
    ("raw_fuel", "expected"),
    [
        ("Propane", "propane"),
        ("LPG", "propane"),
        ("Natural Gas", "natural_gas"),
        ("natural_gas", "natural_gas"),
        ("natural-gas", "natural_gas"),
        ("Natural  Gas", "natural_gas"),
        ("Diesel", "diesel"),
        ("Heating Oil", "heating_oil"),
        ("heating_oil", "heating_oil"),
        ("heating-oil", "heating_oil"),
        ("   ", "propane"),
        (None, "propane"),
        ("Hydrogen", None),
    ],
)
def test_fuel_type_sensor_variants(raw_fuel, expected):
    """FuelTypeSensor normalizes fuel type strings into translated enum keys."""
    item = get_mock_item(DEVICE_TYPE_PROPANE_MONITOR, 1)
    item.apparatusDetail.tuProperties = (
        [MagicMock(type=0, value=raw_fuel)] if raw_fuel is not None else []
    )
    sensor = FuelTypeSensor(MagicMock(), MagicMock(), "12345", item)
    assert sensor.native_value == expected
    if expected is not None:
        assert sensor.native_value in sensor.options


def test_timestamp_sensors_return_none_when_missing():
    """Timestamp sensors return None when the API omits their timestamp fields."""
    entry = MagicMock()
    gen = get_mock_item(
        DEVICE_TYPE_GENERATOR,
        1,
        activation_date=None,
        last_seen=None,
        connection_time=None,
    )
    assert ActivationDateSensor(MagicMock(), entry, "1", gen).native_value is None
    assert LastSeenSensor(MagicMock(), entry, "1", gen).native_value is None
    assert ConnectionTimeSensor(MagicMock(), entry, "1", gen).native_value is None

    propane = Item(
        apparatus=Apparatus(apparatusId=2, type=DEVICE_TYPE_PROPANE_MONITOR),
        apparatusDetail=ApparatusDetail(apparatusId=2, tuProperties=[]),
    )
    assert LastReadingDateSensor(MagicMock(), entry, "2", propane).native_value is None


def test_outdoor_temperature_sensor_unit_fallbacks():
    """OutdoorTemperatureSensor defaults to Celsius when weather/unit missing or C."""
    entry = MagicMock()
    cases = [
        Item(
            apparatus=Apparatus(type=DEVICE_TYPE_GENERATOR),
            apparatusDetail=ApparatusDetail(weather=None),
        ),
        Item(
            apparatus=Apparatus(type=DEVICE_TYPE_GENERATOR),
            apparatusDetail=ApparatusDetail(
                weather=Weather(temperature=None, iconCode=1)
            ),
        ),
        Item(
            apparatus=Apparatus(type=DEVICE_TYPE_GENERATOR),
            apparatusDetail=ApparatusDetail(
                weather=Weather(
                    temperature=Weather.Temperature(value=20.0, unit=None, unitType=1),
                    iconCode=1,
                )
            ),
        ),
        get_mock_item(
            DEVICE_TYPE_GENERATOR,
            1,
            outdoor_temperature=20.0,
            outdoor_temperature_unit="C",
        ),
    ]
    for item in cases:
        sensor = OutdoorTemperatureSensor(MagicMock(), entry, "1", item)
        assert sensor.native_unit_of_measurement == UnitOfTemperature.CELSIUS


def test_last_event_sensor_selection_and_attributes():
    """LastEventSensor is diagnostic, generator-only, and exposes event attributes."""
    entry = MagicMock()
    entry.entry_id = "entry1"
    events = [
        StatusHistoryEvent(
            eventOccurred="2026-12-30T14:08:23.533Z",
            type=ApparatusStatus.READY,
            message="  Your generator is ready to run.  ",
            eCode=0,
            eCodeLabel=None,
        ),
        StatusHistoryEvent(
            eventOccurred="2026-12-30T14:03:13.465Z",
            type=ApparatusStatus.EXERCISING,
            message="Exercising",
            eCode=0,
            eCodeLabel=None,
        ),
    ]
    gen = get_mock_item(DEVICE_TYPE_GENERATOR, 1)
    gen.statusHistory = events
    propane = get_mock_item(DEVICE_TYPE_PROPANE_MONITOR, 1)

    assert LastEventSensor in sensors(gen)
    assert LastEventSensor not in sensors(propane)

    sensor = LastEventSensor(MagicMock(), entry, "12345", gen)
    assert sensor.entity_key == "last_event"
    assert sensor.translation_key == "last_event"
    assert sensor.entity_category == EntityCategory.DIAGNOSTIC
    assert sensor.native_value == "Your generator is ready to run."
    attrs = sensor.extra_state_attributes
    assert attrs["event_occurred"] == "2026-12-30T14:08:23.533Z"
    assert attrs["event_type"] == "Ready"
    assert attrs["event_type_code"] == 1
    assert attrs["error_code"] == 0
    assert attrs["error_code_label"] is None
    assert attrs["recent_events"] == [
        {
            "event_occurred": "2026-12-30T14:08:23.533Z",
            "event_type": "Ready",
            "event_type_code": 1,
            "message": "Your generator is ready to run.",
            "error_code": 0,
            "error_code_label": None,
        },
        {
            "event_occurred": "2026-12-30T14:03:13.465Z",
            "event_type": "Exercising",
            "event_type_code": 3,
            "message": "Exercising",
            "error_code": 0,
            "error_code_label": None,
        },
    ]


def test_last_event_sensor_missing_empty_unknown_and_long_message():
    """LastEventSensor handles missing/blank history, unknown types, and >255 chars."""
    entry = MagicMock()
    entry.entry_id = "entry1"

    gen = get_mock_item(DEVICE_TYPE_GENERATOR, 1)
    sensor = LastEventSensor(MagicMock(), entry, "12345", gen)
    assert sensor.native_value is None
    assert "event_occurred" not in sensor.extra_state_attributes
    assert "recent_events" not in sensor.extra_state_attributes

    gen.statusHistory = []
    assert sensor.native_value is None
    assert "recent_events" not in sensor.extra_state_attributes

    gen.statusHistory = [
        StatusHistoryEvent(
            eventOccurred="2026-12-30T14:08:23.533Z",
            type=999,
            message="   ",
            eCode=1100,
            eCodeLabel="1100",
        )
    ]
    assert sensor.native_value is None
    attrs = sensor.extra_state_attributes
    assert attrs["event_type"] == "Unknown"
    assert attrs["event_type_code"] == 999
    assert attrs["error_code"] == 1100
    assert attrs["error_code_label"] == "1100"
    assert attrs["recent_events"] == [
        {
            "event_occurred": "2026-12-30T14:08:23.533Z",
            "event_type": "Unknown",
            "event_type_code": 999,
            "message": None,
            "error_code": 1100,
            "error_code_label": "1100",
        }
    ]

    gen.statusHistory = [
        StatusHistoryEvent(message="x" * 300, type=None) for _ in range(8)
    ]
    assert sensor.native_value == "x" * 255
    attrs = sensor.extra_state_attributes
    assert attrs["event_type"] is None
    assert len(attrs["recent_events"]) == 5
    assert all(e["message"] == "x" * 255 for e in attrs["recent_events"])


def test_next_maintenance_date_sensor_schedule_and_attributes():
    """NextMaintenanceDateSensor selects soonest date and exposes normalized schedule attributes."""
    entry = MagicMock()
    entry.entry_id = "entry1"
    gen = get_mock_item(DEVICE_TYPE_GENERATOR, 1)
    gen.maintenanceSchedule = [
        MaintenanceScheduleItem(
            type="Perform Schedule A items.",
            date="2028-11-03T00:00:00Z",
            hours="199",
        ),
        MaintenanceScheduleItem(
            type="Perform Schedule B items.",
            date="2030-11-03T00:00:00Z",
            hours="399.5",
        ),
        MaintenanceScheduleItem(
            type="Inspect battery",
            date="2027-11-04T00:00:00Z",
            hours=None,
        ),
        MaintenanceScheduleItem(
            type="Perform Schedule C items.",
            date=None,
            hours=None,
        ),
    ]
    propane = get_mock_item(DEVICE_TYPE_PROPANE_MONITOR, 1)

    assert NextMaintenanceDateSensor in sensors(gen)
    assert NextMaintenanceDateSensor not in sensors(propane)

    sensor = NextMaintenanceDateSensor(MagicMock(), entry, "12345", gen)
    assert sensor.entity_key == "next_maintenance_date"
    assert sensor.translation_key == "next_maintenance_date"
    assert sensor.device_class == SensorDeviceClass.DATE
    assert sensor.icon == "mdi:calendar-clock"
    assert sensor.entity_category is None
    assert sensor.unique_id == "entry1_12345_generac_12345_next_maintenance_date"
    assert sensor.native_value == date(2027, 11, 4)

    attrs = sensor.extra_state_attributes
    assert attrs["next_maintenance_type"] == "Battery Inspection"
    assert attrs["next_maintenance_description"] == "Inspect battery"
    assert attrs["next_maintenance_hours"] is None
    assert attrs["schedule_a_date"] == "2028-11-03"
    assert attrs["schedule_a_hours"] == 199
    assert attrs["schedule_b_date"] == "2030-11-03"
    assert attrs["schedule_b_hours"] == 399.5
    assert attrs["schedule_c_date"] is None
    assert attrs["schedule_c_hours"] is None
    assert attrs["battery_inspection_date"] == "2027-11-04"
    assert attrs["battery_inspection_hours"] is None
    assert len(attrs["schedule"]) == 4
    assert attrs["schedule"][0] == {
        "key": "schedule_a",
        "label": "Schedule A",
        "type": "Perform Schedule A items.",
        "date": "2028-11-03",
        "hours": 199,
    }


def test_next_maintenance_date_sensor_edge_cases():
    """NextMaintenanceDateSensor handles missing, empty, malformed, and custom entries."""
    entry = MagicMock()
    entry.entry_id = "entry1"
    gen = get_mock_item(DEVICE_TYPE_GENERATOR, 1)
    sensor = NextMaintenanceDateSensor(MagicMock(), entry, "12345", gen)

    # None / empty schedule
    assert sensor.native_value is None
    assert "schedule" not in sensor.extra_state_attributes

    gen.maintenanceSchedule = []
    assert sensor.native_value is None
    assert "schedule" not in sensor.extra_state_attributes

    # All-null / malformed dates, negative hours, blank/non-string type
    gen.maintenanceSchedule = [
        MaintenanceScheduleItem(type=None, date="not-a-date", hours="-5"),
        MaintenanceScheduleItem(type="   ", date="   ", hours="N/A"),
    ]
    assert sensor.native_value is None
    attrs = sensor.extra_state_attributes
    assert attrs["next_maintenance_type"] is None
    assert attrs["next_maintenance_description"] is None
    assert attrs["next_maintenance_hours"] is None
    assert attrs["schedule"] == [
        {"key": None, "label": None, "type": None, "date": None, "hours": None},
        {"key": None, "label": None, "type": None, "date": None, "hours": None},
    ]

    # Custom/unrecognized schedule type with valid date still works as fallback
    gen.maintenanceSchedule = [
        MaintenanceScheduleItem(
            type="Check coolant hoses",
            date="2027-06-15",
            hours=50,
        )
    ]
    assert sensor.native_value == date(2027, 6, 15)
    attrs = sensor.extra_state_attributes
    assert attrs["next_maintenance_type"] == "Check coolant hoses"
    assert attrs["next_maintenance_description"] == "Check coolant hoses"
    assert attrs["next_maintenance_hours"] == 50
    assert attrs["schedule"] == [
        {
            "key": None,
            "label": "Check coolant hoses",
            "type": "Check coolant hoses",
            "date": "2027-06-15",
            "hours": 50,
        }
    ]


def test_next_maintenance_date_sensor_dedup_tiebreak_and_formats():
    """Deduplicates repeated keys without clobbering, breaks ties deterministically, and parses date/hour variants."""
    entry = MagicMock()
    entry.entry_id = "entry1"
    gen = get_mock_item(DEVICE_TYPE_GENERATOR, 1)
    sensor = NextMaintenanceDateSensor(MagicMock(), entry, "12345", gen)

    # "Inspect battery" vs "Replace battery" do not collide; duplicate Schedule A keeps soonest dated entry.
    gen.maintenanceSchedule = [
        MaintenanceScheduleItem(
            type="Inspect battery",
            date="2027-11-04T00:00:00z",  # lowercase z
            hours=True,  # bool rejected -> None
        ),
        MaintenanceScheduleItem(
            type="Replace battery",
            date="2030-11-04T12:30:00.500-05:00",  # fractional + offset
            hours=float("nan"),
        ),
        MaintenanceScheduleItem(
            type="Perform Schedule A items.",
            date=None,
            hours=None,
        ),
        MaintenanceScheduleItem(
            type="Perform Schedule A items.",
            date=None,
            hours="200.0",  # fills missing hours when both dates are None
        ),
        MaintenanceScheduleItem(
            type="Perform Schedule A items.",
            date="2028-11-03T00:00:00Z",
            hours=None,
        ),
        MaintenanceScheduleItem(
            type="Perform Schedule A items.",
            date="2028-11-03T00:00:00Z",
            hours="199",  # same date, fills missing hours
        ),
        MaintenanceScheduleItem(
            type="Perform Schedule A items.",
            date="2029-11-03T00:00:00Z",
            hours="250",  # later date must NOT overwrite earlier
        ),
        MaintenanceScheduleItem(
            type="Perform Schedule A items.",
            date=None,
            hours="300",  # null date must NOT overwrite dated entry
        ),
        MaintenanceScheduleItem(
            type="Perform Schedule B items.",
            date="2030-01-01",
            hours=0,  # explicit zero preserved
        ),
        MaintenanceScheduleItem(
            type="Perform Schedule C items.",
            date="2031-01-01",
            hours=float("inf"),
        ),
    ]
    assert sensor.native_value == date(2027, 11, 4)
    attrs = sensor.extra_state_attributes
    assert attrs["next_maintenance_type"] == "Battery Inspection"
    assert attrs["battery_inspection_date"] == "2027-11-04"
    assert attrs["battery_inspection_hours"] is None
    assert attrs["schedule_a_date"] == "2028-11-03"
    assert attrs["schedule_a_hours"] == 199
    assert attrs["schedule_b_date"] == "2030-01-01"
    assert attrs["schedule_b_hours"] == 0
    assert attrs["schedule_c_date"] == "2031-01-01"
    assert attrs["schedule_c_hours"] is None
    # "Replace battery" falls back to key=None instead of clobbering battery_inspection
    assert attrs["schedule"][1]["key"] is None
    assert attrs["schedule"][1]["label"] == "Replace battery"
    assert attrs["schedule"][1]["date"] == "2030-11-04"

    # Equal dates break ties deterministically regardless of API payload order.
    item_a = MaintenanceScheduleItem(
        type="Perform Schedule A items.", date="2028-05-01T00:00:00Z", hours="100"
    )
    item_b = MaintenanceScheduleItem(
        type="Perform Schedule B items.", date="2028-05-01T00:00:00Z", hours="200"
    )
    gen.maintenanceSchedule = [item_b, item_a]
    assert sensor.extra_state_attributes["next_maintenance_type"] == "Schedule A"
    gen.maintenanceSchedule = [item_a, item_b]
    assert sensor.extra_state_attributes["next_maintenance_type"] == "Schedule A"


def test_additional_generator_detail_property_sensors_conditional():
    """Additional generator detail property sensors register only when present and non-empty."""
    gen = get_mock_item(DEVICE_TYPE_GENERATOR, 1)
    baseline = sensors(gen)
    for cls in (
        FuelTypeSensor,
        OilLevelSensor,
        WifiNameSensor,
        G3FirmwareVersionSensor,
        WifiStationStatusSensor,
    ):
        assert cls not in baseline

    # Empty, whitespace, bool, and non-finite float values do not create sensors.
    gen.apparatusDetail.properties.extend(
        [
            ApparatusDetail.Property(
                name="Fuel Type", value="", type=ApparatusDetailsPropertyType.FUEL_TYPE
            ),
            ApparatusDetail.Property(
                name="Oil Level",
                value="   ",
                type=ApparatusDetailsPropertyType.OIL_LEVEL,
            ),
            ApparatusDetail.Property(
                name="WiFi Name",
                value=False,
                type=ApparatusDetailsPropertyType.WIFI_NAME,
            ),
            ApparatusDetail.Property(
                name="G3 Firmware",
                value=float("nan"),
                type=ApparatusDetailsPropertyType.G3_FIRMWARE_VERSION,
            ),
            ApparatusDetail.Property(
                name="WiFi Status",
                value=float("inf"),
                type=ApparatusDetailsPropertyType.WIFI_STATION_STATUS,
            ),
        ]
    )
    with_invalid = sensors(gen)
    for cls in (
        FuelTypeSensor,
        OilLevelSensor,
        WifiNameSensor,
        G3FirmwareVersionSensor,
        WifiStationStatusSensor,
    ):
        assert cls not in with_invalid

    # Non-empty values create all five sensors.
    gen.apparatusDetail.properties = [
        ApparatusDetail.Property(
            name="Fuel Type", value="1", type=ApparatusDetailsPropertyType.FUEL_TYPE
        ),
        ApparatusDetail.Property(
            name="Oil Level", value="2", type=ApparatusDetailsPropertyType.OIL_LEVEL
        ),
        ApparatusDetail.Property(
            name="WIFI STATION SSID/Name",
            value="HomeNet",
            type=ApparatusDetailsPropertyType.WIFI_NAME,
        ),
        ApparatusDetail.Property(
            name="G3 Firmware Version",
            value="1.4.2",
            type=ApparatusDetailsPropertyType.G3_FIRMWARE_VERSION,
        ),
        ApparatusDetail.Property(
            name="Wifi Station Status",
            value="Connected",
            type=ApparatusDetailsPropertyType.WIFI_STATION_STATUS,
        ),
    ]
    with_valid = sensors(gen)
    for cls in (
        FuelTypeSensor,
        OilLevelSensor,
        WifiNameSensor,
        G3FirmwareVersionSensor,
        WifiStationStatusSensor,
    ):
        assert cls in with_valid


def test_additional_generator_detail_property_sensor_values_and_metadata():
    """Verify values, trimming, length clamping, categories, and icons."""
    coordinator = MagicMock()
    entry = MagicMock()
    entry.entry_id = "entry1"
    gen = get_mock_item(DEVICE_TYPE_GENERATOR, 1)
    gen.apparatusDetail.properties = [
        ApparatusDetail.Property(
            name="Fuel Type", value=1, type=ApparatusDetailsPropertyType.FUEL_TYPE
        ),
        ApparatusDetail.Property(
            name="Oil Level",
            value="  2  ",
            type=ApparatusDetailsPropertyType.OIL_LEVEL,
        ),
        ApparatusDetail.Property(
            name="WIFI STATION SSID/Name",
            value="  MyHomeWiFi  ",
            type=ApparatusDetailsPropertyType.WIFI_NAME,
        ),
        ApparatusDetail.Property(
            name="G3 Firmware Version",
            value="2.1.0",
            type=ApparatusDetailsPropertyType.G3_FIRMWARE_VERSION,
        ),
        ApparatusDetail.Property(
            name="Wifi Station Status",
            value="x" * 300,
            type=ApparatusDetailsPropertyType.WIFI_STATION_STATUS,
        ),
    ]

    fuel_type = FuelTypeSensor(coordinator, entry, "12345", gen)
    assert fuel_type.native_value == "natural_gas"
    assert fuel_type.translation_key == "fuel_type"
    assert fuel_type.device_class == SensorDeviceClass.ENUM
    assert fuel_type.entity_category == EntityCategory.DIAGNOSTIC

    oil_level = OilLevelSensor(coordinator, entry, "12345", gen)
    assert oil_level.native_value == "good"
    assert oil_level.translation_key == "oil_level"
    assert oil_level.device_class == SensorDeviceClass.ENUM
    assert oil_level.entity_category is None
    assert oil_level.icon == "mdi:oil-level"

    wifi_name = WifiNameSensor(coordinator, entry, "12345", gen)
    assert wifi_name.native_value == "MyHomeWiFi"
    assert wifi_name.translation_key == "wifi_name"
    assert wifi_name.entity_category == EntityCategory.DIAGNOSTIC
    assert wifi_name.icon == "mdi:wifi"

    firmware = G3FirmwareVersionSensor(coordinator, entry, "12345", gen)
    assert firmware.native_value == "2.1.0"
    assert firmware.translation_key == "g3_firmware_version"
    assert firmware.entity_category == EntityCategory.DIAGNOSTIC
    assert firmware.icon == "mdi:chip"

    wifi_status = WifiStationStatusSensor(coordinator, entry, "12345", gen)
    assert wifi_status.native_value == "x" * 255
    assert wifi_status.translation_key == "wifi_station_status"
    assert wifi_status.entity_category == EntityCategory.DIAGNOSTIC
    assert wifi_status.icon == "mdi:wifi-check"

    # When coordinator updates with an empty item, generator FuelTypeSensor does
    # not fall back to the propane default ("Propane").
    fuel_type.item = Item(apparatus=Apparatus(), apparatusDetail=ApparatusDetail())
    assert fuel_type.native_value is None
    oil_level.item = Item(apparatus=Apparatus(), apparatusDetail=ApparatusDetail())
    assert oil_level.native_value is None


@pytest.mark.parametrize(
    ("raw_value", "expected"),
    [
        ("0", "propane"),
        (0, "propane"),
        (0.0, "propane"),
        ("1", "natural_gas"),
        (1.0, "natural_gas"),
        ("2", "diesel"),
        (2.0, "diesel"),
        ("Liquid Propane", "propane"),
        ("Natural Gas", "natural_gas"),
        ("9", None),
        ("Bi-Fuel", None),
        (float("nan"), None),
        (float("inf"), None),
    ],
)
def test_generator_fuel_type_mapping(raw_value, expected):
    """Generator FuelType maps Mobile Link codes/labels to enum keys and returns None for unknown values."""
    gen = get_mock_item(DEVICE_TYPE_GENERATOR, 1)
    gen.apparatusDetail.properties = [
        ApparatusDetail.Property(
            name="Fuel Type",
            value=raw_value,
            type=ApparatusDetailsPropertyType.FUEL_TYPE,
        )
    ]
    sensor = FuelTypeSensor(MagicMock(), MagicMock(), "12345", gen)
    assert sensor.native_value == expected


@pytest.mark.parametrize(
    ("raw_value", "expected"),
    [
        ("0", "fault"),
        (0, "fault"),
        ("1", "low"),
        (1, "low"),
        ("2", "good"),
        (2.0, "good"),
        ("3", "good"),
        (" 4 ", "fault"),
        ("Normal", None),
        (float("nan"), None),
    ],
)
def test_generator_oil_level_mapping(raw_value, expected):
    """OilLevel maps Yellowstone codes to enum keys and returns None for unknown values."""
    gen = get_mock_item(DEVICE_TYPE_GENERATOR, 1)
    gen.apparatusDetail.properties = [
        ApparatusDetail.Property(
            name="Oil Level",
            value=raw_value,
            type=ApparatusDetailsPropertyType.OIL_LEVEL,
        )
    ]
    sensor = OilLevelSensor(MagicMock(), MagicMock(), "12345", gen)
    assert sensor.native_value == expected


def test_rated_power_sensor_parsing_and_attributes():
    """RatedPowerSensor parses kW/W strings, handles kVA safely, and exposes diagnostic metadata."""
    gen = get_mock_item(DEVICE_TYPE_GENERATOR, 1)
    assert RatedPowerSensor in sensors(gen)

    # Without specifications
    sensor = RatedPowerSensor(MagicMock(), MagicMock(), "12345", gen)
    assert sensor.entity_key == "rated_power"
    assert sensor.entity_category == EntityCategory.DIAGNOSTIC
    assert sensor.entity_registry_enabled_default is False
    assert sensor.device_class == SensorDeviceClass.POWER
    assert sensor.native_unit_of_measurement == UnitOfPower.KILO_WATT
    assert sensor.native_value is None
    assert "rated_output" not in sensor.extra_state_attributes

    # Standard "16 kW" string + productType & description
    gen.specifications = ApparatusInfo(
        productType="Air-Cooled",
        description="16KW GUARDIAN-NO T/SW AL",
        attributes=[
            ApparatusAttribute(name="Voltage", value="240 V", type=0),
            ApparatusAttribute(name="Rated Output", value="16 kW", type=1),
        ],
    )
    assert sensor.native_value == 16.0
    attrs = sensor.extra_state_attributes
    assert attrs["rated_output"] == "16 kW"
    assert attrs["product_type"] == "Air-Cooled"
    assert attrs["description"] == "16KW GUARDIAN-NO T/SW AL"

    # Watts converted to kW
    gen.specifications = ApparatusInfo(
        attributes=[ApparatusAttribute(name="Output", value="24,000 W")]
    )
    assert sensor.native_value == 24.0
    assert sensor.extra_state_attributes["rated_output"] == "24,000 W"

    # Numeric value with kW-named attribute (skipping bool/non-kW numeric/blank first)
    gen.specifications = ApparatusInfo(
        attributes=[
            ApparatusAttribute(name="Rated Power Flag", value=True),
            ApparatusAttribute(name="Rated Power Count", value=4),
            ApparatusAttribute(name="Rated Power Empty", value="   "),
            ApparatusAttribute(name="Rated kW", value=22),
        ]
    )
    assert sensor.native_value == 22.0

    # Plain numeric string with kW-named attribute
    gen.specifications = ApparatusInfo(
        attributes=[
            ApparatusAttribute(name="Rated kW", value="7.5"),
        ]
    )
    assert sensor.native_value == 7.5

    # kVA unit returns None for kW sensor while preserving raw rated_output attribute;
    # unrelated or lower-priority attributes cannot hijack native_value or fallback_raw.
    gen.specifications = ApparatusInfo(
        attributes=[
            ApparatusAttribute(name="Fuel Capacity", value="50 gal"),
            ApparatusAttribute(name="Rated Output", value="20 kVA"),
            ApparatusAttribute(name="Battery Charger", value="120 W"),
            ApparatusAttribute(name="Output", value="10 kW"),
        ]
    )
    assert sensor.native_value is None
    assert sensor.extra_state_attributes["rated_output"] == "20 kVA"

    # Excluded accessory power attributes do not beat Rated Output
    gen.specifications = ApparatusInfo(
        attributes=[
            ApparatusAttribute(name="Charger Output", value="50 W"),
            ApparatusAttribute(name="Rated Output", value="22 kW"),
        ]
    )
    assert sensor.native_value == 22.0

    # Negative, decimal-comma, malformed-comma, range, slash, sub-milliwatt, and underscore inputs
    for bad_value in (
        "0 kW",
        "-16 kW",
        "-500 W",
        "1,5 kW",
        "16,5 kW",
        "1,2345 kW",
        "1,234,56 kW",
        "16-22 kW",
        "14/16 kW",
        "0.1 W",
    ):
        gen.specifications = ApparatusInfo(
            attributes=[ApparatusAttribute(name="Rated Output", value=bad_value)]
        )
        assert sensor.native_value is None, bad_value

    gen.specifications = ApparatusInfo(
        attributes=[ApparatusAttribute(name="Rated kW", value="1_6")]
    )
    assert sensor.native_value is None


def test_warranty_expiration_sensor():
    """WarrantyExpirationSensor parses naive ISO dates and exposes warranty metadata."""
    gen = get_mock_item(DEVICE_TYPE_GENERATOR, 1)
    assert WarrantyExpirationSensor in sensors(gen)

    # Without warranty
    sensor = WarrantyExpirationSensor(MagicMock(), MagicMock(), "12345", gen)
    assert sensor.entity_key == "warranty_expiration"
    assert sensor.entity_category == EntityCategory.DIAGNOSTIC
    assert sensor.entity_registry_enabled_default is False
    assert sensor.device_class == SensorDeviceClass.DATE
    assert sensor.native_value is None
    assert "description" not in sensor.extra_state_attributes

    # Full warranty payload (naive ISO timestamps without timezone suffix)
    gen.warranty = ApparatusWarranty(
        number="11",
        description="3 Years Parts, 2 Years Labor, 2 Years Travel, 5 Years Engine & Alternator",
        startDate="2021-02-26T00:00:00",
        expirationDate="2026-02-25T00:00:00",
        duration="5 Years",
        lastUpdated="2026-12-29T13:59:19",
    )
    assert sensor.native_value == date(2026, 2, 25)
    attrs = sensor.extra_state_attributes
    assert (
        attrs["description"]
        == "3 Years Parts, 2 Years Labor, 2 Years Travel, 5 Years Engine & Alternator"
    )
    assert attrs["start_date"] == "2021-02-26"
    assert attrs["duration"] == "5 Years"

    # Missing / invalid dates, .NET DateTime.MinValue, and blank strings
    gen.warranty = ApparatusWarranty(
        description="   ",
        startDate="0001-01-01T00:00:00",
        expirationDate="invalid",
        duration=None,
    )
    assert sensor.native_value is None
    attrs = sensor.extra_state_attributes
    assert attrs["description"] is None
    assert attrs["start_date"] is None
    assert attrs["duration"] is None


def test_exercise_schedule_sensor():
    """ExerciseScheduleSensor maps intervals, exposes raw parameters, and sanitizes bad values."""
    gen = get_mock_item(DEVICE_TYPE_GENERATOR, 1)
    propane = get_mock_item(DEVICE_TYPE_PROPANE_MONITOR, 1)
    assert ExerciseScheduleSensor in sensors(gen)
    assert ExerciseScheduleSensor not in sensors(propane)

    sensor = ExerciseScheduleSensor(MagicMock(), MagicMock(), "12345", gen)
    assert sensor.entity_key == "exercise_schedule"
    assert sensor.entity_category == EntityCategory.DIAGNOSTIC
    assert sensor.entity_registry_enabled_default is True
    assert sensor.device_class == SensorDeviceClass.ENUM
    assert sensor.options == ["weekly", "biweekly", "monthly", "not_set"]
    assert sensor.native_value is None
    assert "schedule_is_set" not in sensor.extra_state_attributes

    # Panel 21 weekly schedule
    gen.exerciseSchedule = ExerciseSchedule(
        apparatusId=12345,
        apparatusPanelId="21",
        scheduleIsSet=True,
        interval=0,
        day=1,
        timeUtc="11:00:00",
    )
    assert sensor.native_value == "weekly"
    attrs = sensor.extra_state_attributes
    assert attrs["schedule_is_set"] is True
    assert attrs["interval"] == "weekly"
    assert attrs["interval_code"] == 0
    assert attrs["day"] == 1
    assert attrs["time_utc"] == "11:00:00"
    assert "smart_exercise_enabled" not in attrs
    assert "transfer_interval" not in attrs

    # Biweekly and monthly with panel >= 23 fields
    gen.exerciseSchedule = ExerciseSchedule(
        scheduleIsSet=True,
        interval=1,
        day=4,
        timeUtc=" 14:30:00 ",
        timeZoneOffset=-5,
        duration=12,
        lowSpeedEnabled=True,
        smartExerciseEnabled=False,
        transferInterval=2,
    )
    assert sensor.native_value == "biweekly"
    attrs = sensor.extra_state_attributes
    assert attrs["interval"] == "biweekly"
    assert attrs["interval_code"] == 1
    assert attrs["day"] == 4
    assert attrs["time_utc"] == "14:30:00"
    assert attrs["time_zone_offset"] == -5
    assert attrs["duration"] == 12
    assert attrs["low_speed_enabled"] is True
    assert attrs["smart_exercise_enabled"] is False
    assert attrs["transfer_interval"] == "six_months"
    assert attrs["transfer_interval_code"] == 2

    gen.exerciseSchedule = ExerciseSchedule(
        scheduleIsSet=True,
        interval=2,
        day=15,
        timeUtc="16:00:00",
        transferInterval=99,
    )
    assert sensor.native_value == "monthly"
    attrs = sensor.extra_state_attributes
    assert attrs["day"] == 15
    assert attrs["transfer_interval"] is None
    assert attrs["transfer_interval_code"] == 99

    # scheduleIsSet=False reports not_set even if interval is present
    gen.exerciseSchedule = ExerciseSchedule(
        scheduleIsSet=False,
        interval=0,
        day=1,
        timeUtc="11:00:00",
    )
    assert sensor.native_value == "not_set"
    assert sensor.extra_state_attributes["schedule_is_set"] is False

    # scheduleIsSet=None does not report "weekly" on a default interval=0
    gen.exerciseSchedule = ExerciseSchedule(
        scheduleIsSet=None,
        interval=0,
        day=0,
        timeUtc=None,
        timeZoneOffset=0,
        duration=0,
        lowSpeedEnabled=False,
        transferInterval=0,
    )
    assert sensor.native_value is None
    attrs = sensor.extra_state_attributes
    assert attrs["schedule_is_set"] is None
    assert attrs["interval"] == "weekly"
    assert attrs["interval_code"] == 0
    assert attrs["time_zone_offset"] == 0
    assert attrs["duration"] == 0
    assert attrs["low_speed_enabled"] is False
    assert attrs["transfer_interval"] == "never"
    assert attrs["transfer_interval_code"] == 0

    # Unknown interval, bool interval, and non-finite/blank/non-scalar optional fields
    gen.exerciseSchedule = ExerciseSchedule(
        scheduleIsSet=True,
        interval=99,
        day=True,
        timeUtc="   ",
        timeZoneOffset=float("nan"),
        duration={"minutes": 12},
    )
    assert sensor.native_value is None
    attrs = sensor.extra_state_attributes
    assert attrs["interval"] is None
    assert attrs["interval_code"] == 99
    assert attrs["day"] is None
    assert attrs["time_utc"] is None
    assert "time_zone_offset" not in attrs
    assert "duration" not in attrs

    gen.exerciseSchedule = ExerciseSchedule(scheduleIsSet=True, interval=True)
    assert sensor.native_value is None
    assert sensor.extra_state_attributes["interval_code"] is None

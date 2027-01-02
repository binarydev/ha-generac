"""Sensor platform for generac."""
import math
import re
from datetime import date
from datetime import datetime
from typing import Type

from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.components.sensor import SensorEntity
from homeassistant.components.sensor.const import SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.const import PERCENTAGE
from homeassistant.const import UnitOfElectricPotential
from homeassistant.const import UnitOfPower
from homeassistant.const import UnitOfTemperature
from homeassistant.const import UnitOfTime
from homeassistant.const import UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_FUEL_BURN_RATE
from .const import DEFAULT_FUEL_BURN_RATE
from .const import DEVICE_TYPE_GENERATOR
from .const import DEVICE_TYPE_PROPANE_MONITOR
from .const import DOMAIN
from .coordinator import GeneracDataUpdateCoordinator
from .entity import GeneracEntity
from .models import ApparatusDetailsPropertyType
from .models import ApparatusInfo
from .models import ApparatusPropertyType
from .models import ApparatusStatus
from .models import ExerciseInterval
from .models import GeneratorFuelType
from .models import GeneratorTransferInterval
from .models import Item
from .models import MaintenanceScheduleItem
from .models import StatusHistoryEvent
from .utils import entry_options
from .utils import get_active_error_code
from .utils import get_detail_property_value
from .utils import safe_float as _safe_float

_PROP_GENERATOR_FUEL_LEVEL = ApparatusDetailsPropertyType.FUEL_LEVEL
_TU_PROP_FUEL_LEVEL = 9

_GENERATOR_STATUS_KEYS: dict[int, str] = {
    ApparatusStatus.READY: "ready",
    ApparatusStatus.RUNNING: "running",
    ApparatusStatus.EXERCISING: "exercising",
    ApparatusStatus.WARNING: "warning",
    ApparatusStatus.FAULT: "fault",
    ApparatusStatus.COMMS_ISSUE: "communication_issue",
    ApparatusStatus.DISCONNECTED: "disconnected",
    ApparatusStatus.SWITCHED_OFF: "switched_off",
    ApparatusStatus.SERVICE_MODE: "service_mode",
}

_GENERATOR_STATUS_LABELS: dict[int, str] = {
    ApparatusStatus.UNKNOWN: "Unknown",
    ApparatusStatus.READY: "Ready",
    ApparatusStatus.RUNNING: "Running",
    ApparatusStatus.EXERCISING: "Exercising",
    ApparatusStatus.WARNING: "Warning",
    ApparatusStatus.FAULT: "Fault",
    ApparatusStatus.COMMS_ISSUE: "Communication Issue",
    ApparatusStatus.DISCONNECTED: "Disconnected",
    ApparatusStatus.SWITCHED_OFF: "Switched Off",
    ApparatusStatus.SERVICE_MODE: "Service Mode",
}

_DEVICE_TYPE_KEYS: dict[str, str] = {
    "wifi": "wifi",
    "eth": "ethernet",
    "lte": "mobile_data",
    "cdma": "mobile_data",
    "lte-tankutility-v2": "lte_tankutility_v2",
}

_FUEL_TYPE_KEYS: dict[str, str] = {
    "propane": "propane",
    "lp": "propane",
    "lpg": "propane",
    "liquid propane": "propane",
    "natural gas": "natural_gas",
    "ng": "natural_gas",
    "diesel": "diesel",
    "heating oil": "heating_oil",
    "oil": "heating_oil",
}

_GENERATOR_FUEL_TYPE_KEYS: dict[str, str] = {
    str(int(GeneratorFuelType.LIQUID_PROPANE)): "propane",
    str(int(GeneratorFuelType.NATURAL_GAS)): "natural_gas",
    str(int(GeneratorFuelType.DIESEL)): "diesel",
}

# Yellowstone oil level codes (detail property 130):
# 0/4 = Fault, 1 = Low, 2/3 = Good.
_OIL_LEVEL_KEYS: dict[str, str] = {
    "0": "fault",
    "1": "low",
    "2": "good",
    "3": "good",
    "4": "fault",
}

_EXERCISE_INTERVAL_KEYS: dict[int, str] = {
    int(ExerciseInterval.WEEKLY): "weekly",
    int(ExerciseInterval.BIWEEKLY): "biweekly",
    int(ExerciseInterval.MONTHLY): "monthly",
}

_TRANSFER_INTERVAL_KEYS: dict[int, str] = {
    int(GeneratorTransferInterval.NEVER): "never",
    int(GeneratorTransferInterval.THREE_MONTHS): "three_months",
    int(GeneratorTransferInterval.SIX_MONTHS): "six_months",
    int(GeneratorTransferInterval.TWELVE_MONTHS): "twelve_months",
}


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
):
    """Set up sensor platform."""
    coordinator: GeneracDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    data = coordinator.data
    if isinstance(data, dict):
        async_add_entities(
            sensor(coordinator, entry, device_id, item)
            for device_id, item in data.items()
            for sensor in sensors(item)
        )


def sensors(item: Item) -> list[Type[GeneracEntity]]:
    """Decide what sensors to use based on device type.

    Presence of `tuProperties` indicates a propane tank monitor.
    Presence of `properties` indicates a generator
    """
    if item.apparatus.type == DEVICE_TYPE_GENERATOR:
        lst = [
            StatusSensor,
            RunTimeSensor,
            ProtectionTimeSensor,
            ActivationDateSensor,
            LastSeenSensor,
            ConnectionTimeSensor,
            BatteryVoltageSensor,
            DeviceTypeSensor,
            DealerEmailSensor,
            DealerNameSensor,
            DealerPhoneSensor,
            AddressSensor,
            StatusTextSensor,
            StatusLabelSensor,
            ErrorCodeSensor,
            SerialNumberSensor,
            ModelNumberSensor,
            DeviceSsidSensor,
            PanelIDSensor,
            # Always created for generators so existing registry entries are
            # never orphaned; it reports unknown when the value is missing.
            SignalStrengthSensor,
            HoursUntilServiceSensor,
            NextMaintenanceDateSensor,
            ExerciseScheduleSensor,
            LastEventSensor,
            RatedPowerSensor,
            WarrantyExpirationSensor,
        ]
        if _generator_fuel_level(item) is not None:
            lst.append(FuelLevelSensor)
        if _generator_fuel_type(item) is not None:
            lst.append(FuelTypeSensor)
        if (
            _detail_property_enum(
                item, ApparatusDetailsPropertyType.OIL_LEVEL, _OIL_LEVEL_KEYS
            )
            is not None
        ):
            lst.append(OilLevelSensor)
        for prop_type, sensor_cls in _CONDITIONAL_GENERATOR_DETAIL_SENSORS:
            if _detail_property_text(item, prop_type) is not None:
                lst.append(sensor_cls)
    elif item.apparatus.type == DEVICE_TYPE_PROPANE_MONITOR:
        lst = [
            StatusSensor,
            CapacitySensor,
            FuelLevelSensor,
            RemainingFuelSensor,
            EstimatedRuntimeSensor,
            FuelTypeSensor,
            OrientationSensor,
            LastReadingDateSensor,
            BatteryLevelSensor,
            AddressSensor,
            DeviceTypeSensor,
        ]
    else:
        lst = []
    if (
        item.apparatusDetail.weather is not None
        and item.apparatusDetail.weather.temperature is not None
        and item.apparatusDetail.weather.temperature.value is not None
    ):
        lst.append(OutdoorTemperatureSensor)
    if (
        SignalStrengthSensor not in lst
        and get_apparatus_property_value(item, "signalStrength") is not None
    ):
        lst.append(SignalStrengthSensor)
    if get_apparatus_property_value(item, "batteryLevel") is not None:
        lst.append(DeviceBatteryLevelSensor)
    if (
        get_detail_property_value(item, ApparatusDetailsPropertyType.EXERCISE_MINUTES)
        is not None
    ):
        lst.append(ExerciseMinutesSensor)
    return lst


def format_timestamp(time_string: str) -> datetime:
    """Format timestamp regardless of whether milliseconds are present."""
    time_format = "%Y-%m-%dT%H:%M:%S%z"
    if "." in time_string:
        time_format = "%Y-%m-%dT%H:%M:%S.%f%z"

    return datetime.strptime(time_string, time_format)


def get_prop_value(props, type_num: int, default_val):
    """Return the value of a property based on type code."""
    if props is None:
        return default_val
    val = next(
        (prop.value for prop in props if prop.type == type_num),
        default_val,
    )
    return val


def get_apparatus_property_value(item: Item, field: str):
    """Return a scalar field from the apparatus property payload."""
    if item.apparatus.properties is None:
        return None
    for prop in item.apparatus.properties:
        value = prop.value
        if isinstance(value, list) or value is None:
            continue
        attr_value = getattr(value, field, None)
        if attr_value is not None:
            return attr_value
    return None


def _generator_fuel_level(item: Item) -> float | None:
    """Return generator fuel level percentage (detail property 74) if valid."""
    level = _safe_float(
        get_detail_property_value(item, _PROP_GENERATOR_FUEL_LEVEL),
        "fuel_level",
    )
    if level is None or level < 0 or level > 100:
        return None
    return level


_MAX_PROPERTY_TEXT_LENGTH = 255


def _detail_property_text(item: Item, property_type: int) -> str | None:
    """Return a detail property value as a non-empty trimmed string, or None."""
    val = get_detail_property_value(item, property_type)
    if val is None or isinstance(val, (bool, dict, list)):
        return None
    if isinstance(val, float) and not math.isfinite(val):
        return None
    cleaned = str(val).strip()
    if not cleaned:
        return None
    return cleaned[:_MAX_PROPERTY_TEXT_LENGTH]


def _detail_property_enum(
    item: Item, property_type: int, mapping: dict[str, str]
) -> str | None:
    """Return a mapped enum translation key for a detail property, or None."""
    val = get_detail_property_value(item, property_type)
    if isinstance(val, float) and math.isfinite(val) and val.is_integer():
        raw = str(int(val))
    else:
        raw = _detail_property_text(item, property_type)
    if raw is None:
        return None
    return mapping.get(raw)


def _generator_fuel_type(item: Item) -> str | None:
    """Return normalized generator fuel type enum key (detail property 88), or None."""
    mapped = _detail_property_enum(
        item, ApparatusDetailsPropertyType.FUEL_TYPE, _GENERATOR_FUEL_TYPE_KEYS
    )
    if mapped is not None:
        return mapped
    raw = _detail_property_text(item, ApparatusDetailsPropertyType.FUEL_TYPE)
    if raw is None:
        return None
    normalized = re.sub(r"[\s_-]+", " ", raw.lower())
    return _FUEL_TYPE_KEYS.get(normalized)


def _remaining_gallons(item: Item) -> float | None:
    """Compute remaining propane volume in gallons from tank capacity and level."""
    capacity = _safe_float(
        get_prop_value(item.apparatusDetail.tuProperties, 1, None),
        "capacity",
    )
    fuel_level = _safe_float(
        get_prop_value(item.apparatusDetail.tuProperties, _TU_PROP_FUEL_LEVEL, None),
        "fuel_level",
    )
    if capacity is None or capacity <= 0 or fuel_level is None or fuel_level < 0:
        return None
    return round(capacity * (fuel_level / 100.0), 2)


def _get_fuel_burn_rate(config_entry: ConfigEntry) -> float:
    """Return a positive fuel burn rate (gal/h) from options or default."""
    rate = _safe_float(
        entry_options(config_entry).get(CONF_FUEL_BURN_RATE, DEFAULT_FUEL_BURN_RATE),
        CONF_FUEL_BURN_RATE,
    )
    if rate is None or rate <= 0:
        return DEFAULT_FUEL_BURN_RATE
    return rate


class StatusSensor(GeneracEntity, SensorEntity):
    """generac Sensor class."""

    entity_key = "status"

    options = [
        "ready",
        "running",
        "exercising",
        "warning",
        "fault",
        "communication_issue",
        "disconnected",
        "switched_off",
        "service_mode",
        "online",
        "offline",
    ]
    device_class = SensorDeviceClass.ENUM
    icon = "mdi:power"

    @property
    def native_value(self):
        """Return the state of the sensor."""
        if self.aparatus.type == DEVICE_TYPE_GENERATOR:
            return _GENERATOR_STATUS_KEYS.get(self.aparatus_detail.apparatusStatus)
        val = get_prop_value(
            self.aparatus.properties, ApparatusPropertyType.DEVICE, None
        )
        if val is None or val.status is None:
            return None
        normalized = re.sub(r"[\s-]+", "_", str(val.status).strip().lower())
        return normalized if normalized in self.options else None


class DeviceTypeSensor(GeneracEntity, SensorEntity):
    """generac Sensor class."""

    entity_key = "device_type"

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    options = [
        "wifi",
        "ethernet",
        "mobile_data",
        "lte_tankutility_v2",
    ]
    device_class = SensorDeviceClass.ENUM

    @property
    def native_value(self):
        """Return the state of the sensor."""
        raw = self.aparatus_detail.deviceType
        if raw is None:
            return None
        return _DEVICE_TYPE_KEYS.get(str(raw).strip().lower())


class RunTimeSensor(GeneracEntity, SensorEntity):
    """generac Sensor class."""

    entity_key = "run_time"

    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    device_class = SensorDeviceClass.DURATION
    native_unit_of_measurement = "h"

    @property
    def native_value(self):
        """Return the state of the sensor."""
        val = get_prop_value(
            self.aparatus_detail.properties,
            ApparatusDetailsPropertyType.ENGINE_HOURS,
            None,
        )
        return _safe_float(val, "run_time")


class ProtectionTimeSensor(GeneracEntity, SensorEntity):
    """generac Sensor class."""

    entity_key = "protection_time"

    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    device_class = SensorDeviceClass.DURATION
    native_unit_of_measurement = "h"

    @property
    def native_value(self):
        """Return the state of the sensor."""
        val = get_prop_value(
            self.aparatus_detail.properties,
            ApparatusDetailsPropertyType.HOURS_OF_PROTECTION,
            None,
        )
        return _safe_float(val, "protection_time")


class ActivationDateSensor(GeneracEntity, SensorEntity):
    """generac Sensor class."""

    entity_key = "activation_date"

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    device_class = SensorDeviceClass.TIMESTAMP

    @property
    def native_value(self):
        """Return the state of the sensor."""
        if self.aparatus_detail.activationDate is None:
            return None

        return format_timestamp(self.aparatus_detail.activationDate)


class LastSeenSensor(GeneracEntity, SensorEntity):
    """generac Sensor class."""

    entity_key = "last_seen"

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    device_class = SensorDeviceClass.TIMESTAMP

    @property
    def native_value(self):
        """Return the state of the sensor."""
        if self.aparatus_detail.lastSeen is None:
            return None

        return format_timestamp(self.aparatus_detail.lastSeen)


class ConnectionTimeSensor(GeneracEntity, SensorEntity):
    """generac Sensor class."""

    entity_key = "connection_time"

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    device_class = SensorDeviceClass.TIMESTAMP

    @property
    def native_value(self):
        """Return the state of the sensor."""
        if self.aparatus_detail.connectionTimestamp is None:
            return None

        return format_timestamp(self.aparatus_detail.connectionTimestamp)


class BatteryVoltageSensor(GeneracEntity, SensorEntity):
    """generac Sensor class."""

    entity_key = "battery_voltage"

    _attr_state_class = SensorStateClass.MEASUREMENT
    device_class = SensorDeviceClass.VOLTAGE
    native_unit_of_measurement = UnitOfElectricPotential.VOLT
    suggested_display_precision = 1

    @property
    def native_value(self):
        """Return the state of the sensor."""
        val = get_prop_value(
            self.aparatus_detail.properties,
            ApparatusDetailsPropertyType.BATTERY_VOLTAGE,
            None,
        )
        return _safe_float(val, "battery_voltage")


class ExerciseMinutesSensor(GeneracEntity, SensorEntity):
    """Exercise duration reported by Mobile Link."""

    entity_key = "exercise_minutes"

    _attr_state_class = SensorStateClass.MEASUREMENT
    device_class = SensorDeviceClass.DURATION
    native_unit_of_measurement = "min"

    @property
    def native_value(self):
        """Return the state of the sensor."""
        return _safe_float(
            get_detail_property_value(
                self.item, ApparatusDetailsPropertyType.EXERCISE_MINUTES
            ),
            "exercise_minutes",
        )


class OutdoorTemperatureSensor(GeneracEntity, SensorEntity):
    """generac Sensor class."""

    entity_key = "outdoor_temperature"

    _attr_state_class = SensorStateClass.MEASUREMENT
    device_class = SensorDeviceClass.TEMPERATURE

    @property
    def native_unit_of_measurement(self):
        if (
            self.aparatus_detail.weather is None
            or self.aparatus_detail.weather.temperature is None
            or self.aparatus_detail.weather.temperature.unit is None
        ):
            return UnitOfTemperature.CELSIUS
        if "f" in self.aparatus_detail.weather.temperature.unit.lower():
            return UnitOfTemperature.FAHRENHEIT
        return UnitOfTemperature.CELSIUS

    @property
    def native_value(self):
        """Return the state of the sensor."""
        if (
            self.aparatus_detail.weather is None
            or self.aparatus_detail.weather.temperature is None
            or self.aparatus_detail.weather.temperature.value is None
        ):
            return None
        return self.aparatus_detail.weather.temperature.value


class SerialNumberSensor(GeneracEntity, SensorEntity):
    entity_key = "serial_number"

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self):
        """Return the state of the sensor."""
        return self.aparatus.serialNumber


class ModelNumberSensor(GeneracEntity, SensorEntity):
    entity_key = "model_number"

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self):
        """Return the state of the sensor."""
        return self.aparatus.modelNumber


class DeviceSsidSensor(GeneracEntity, SensorEntity):
    entity_key = "device_ssid"

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self):
        """Return the state of the sensor."""
        return self.aparatus_detail.deviceSsid


class StatusLabelSensor(GeneracEntity, SensorEntity):
    entity_key = "status_label"

    @property
    def native_value(self):
        """Return the state of the sensor."""
        return self.aparatus_detail.statusLabel


class StatusTextSensor(GeneracEntity, SensorEntity):
    entity_key = "status_text"

    @property
    def native_value(self):
        """Return the state of the sensor."""
        return self.aparatus_detail.statusText


class ErrorCodeSensor(GeneracEntity, SensorEntity):
    """Active generator fault or error code reported by Mobile Link."""

    entity_key = "error_code"

    _attr_icon = "mdi:alert-octagon-outline"

    @property
    def native_value(self):
        """Return the active error code label if a fault or warning is present."""
        return get_active_error_code(self.aparatus_detail)


class AddressSensor(GeneracEntity, SensorEntity):
    entity_key = "address"

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self):
        """Return the state of the sensor."""
        return self.aparatus.localizedAddress


class DealerNameSensor(GeneracEntity, SensorEntity):
    entity_key = "dealer_name"

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self):
        """Return the state of the sensor."""
        return self.aparatus.preferredDealerName


class DealerEmailSensor(GeneracEntity, SensorEntity):
    entity_key = "dealer_email"

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self):
        """Return the state of the sensor."""
        return self.aparatus.preferredDealerEmail


class DealerPhoneSensor(GeneracEntity, SensorEntity):
    entity_key = "dealer_phone"

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self):
        """Return the state of the sensor."""
        return self.aparatus.preferredDealerPhone


class PanelIDSensor(GeneracEntity, SensorEntity):
    entity_key = "panel_id"

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self):
        """Return the state of the sensor."""
        return self.aparatus.panelId


# Propane Tank Monitor and Fuel Sensors
class CapacitySensor(GeneracEntity, SensorEntity):
    """generac Sensor class."""

    entity_key = "capacity"

    _attr_device_class = SensorDeviceClass.VOLUME_STORAGE
    _attr_native_unit_of_measurement = UnitOfVolume.GALLONS
    _attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def native_value(self):
        """Return the state of the sensor."""
        val = get_prop_value(self.aparatus_detail.tuProperties, 1, None)
        return _safe_float(val, "capacity")


class FuelTypeSensor(GeneracEntity, SensorEntity):
    """Fuel type reported for propane monitors and generators."""

    entity_key = "fuel_type"

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    device_class = SensorDeviceClass.ENUM
    options = [
        "propane",
        "natural_gas",
        "diesel",
        "heating_oil",
    ]

    def __init__(
        self,
        coordinator: GeneracDataUpdateCoordinator,
        config_entry: ConfigEntry,
        device_id: str,
        item: Item,
    ) -> None:
        """Initialize the fuel type sensor and remember its device type."""
        super().__init__(coordinator, config_entry, device_id, item)
        self._device_type = item.apparatus.type

    @property
    def _effective_device_type(self) -> int | None:
        """Return current apparatus type, falling back to initial type when empty."""
        return (
            self.aparatus.type if self.aparatus.type is not None else self._device_type
        )

    @property
    def native_value(self):
        """Return the fuel type translation key."""
        if self._effective_device_type == DEVICE_TYPE_GENERATOR:
            return _generator_fuel_type(self.item)
        raw = get_prop_value(self.aparatus_detail.tuProperties, 0, None)
        if raw is None:
            return "propane"
        normalized = re.sub(r"[\s_-]+", " ", str(raw).strip().lower())
        if not normalized:
            return "propane"
        return _FUEL_TYPE_KEYS.get(normalized)


class OilLevelSensor(GeneracEntity, SensorEntity):
    """Generator oil level reported by Mobile Link."""

    entity_key = "oil_level"

    device_class = SensorDeviceClass.ENUM
    options = ["good", "low", "fault"]
    _attr_icon = "mdi:oil-level"

    @property
    def native_value(self):
        """Return the reported oil level translation key."""
        return _detail_property_enum(
            self.item, ApparatusDetailsPropertyType.OIL_LEVEL, _OIL_LEVEL_KEYS
        )


class WifiNameSensor(GeneracEntity, SensorEntity):
    """Wi-Fi station SSID reported by Mobile Link."""

    entity_key = "wifi_name"

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:wifi"

    @property
    def native_value(self):
        """Return the Wi-Fi station name."""
        return _detail_property_text(self.item, ApparatusDetailsPropertyType.WIFI_NAME)


class G3FirmwareVersionSensor(GeneracEntity, SensorEntity):
    """G3 controller firmware version reported by Mobile Link."""

    entity_key = "g3_firmware_version"

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:chip"

    @property
    def native_value(self):
        """Return the G3 firmware version."""
        return _detail_property_text(
            self.item, ApparatusDetailsPropertyType.G3_FIRMWARE_VERSION
        )


class WifiStationStatusSensor(GeneracEntity, SensorEntity):
    """Wi-Fi station connection status reported by Mobile Link."""

    entity_key = "wifi_station_status"

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:wifi-check"

    @property
    def native_value(self):
        """Return the Wi-Fi station status."""
        return _detail_property_text(
            self.item, ApparatusDetailsPropertyType.WIFI_STATION_STATUS
        )


_CONDITIONAL_GENERATOR_DETAIL_SENSORS: tuple[
    tuple[ApparatusDetailsPropertyType, Type[GeneracEntity]], ...
] = (
    (ApparatusDetailsPropertyType.WIFI_NAME, WifiNameSensor),
    (ApparatusDetailsPropertyType.G3_FIRMWARE_VERSION, G3FirmwareVersionSensor),
    (ApparatusDetailsPropertyType.WIFI_STATION_STATUS, WifiStationStatusSensor),
)


class OrientationSensor(GeneracEntity, SensorEntity):
    """generac Sensor class."""

    entity_key = "orientation"

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self):
        """Return the state of the sensor."""
        return get_prop_value(self.aparatus_detail.tuProperties, 2, None)


class BatteryLevelSensor(GeneracEntity, SensorEntity):
    """generac Sensor class."""

    entity_key = "battery_level"

    @property
    def native_value(self):
        """Return the state of the sensor."""
        return get_prop_value(self.aparatus_detail.tuProperties, 17, None)


class LastReadingDateSensor(GeneracEntity, SensorEntity):
    """generac Sensor class."""

    entity_key = "last_reading"

    device_class = SensorDeviceClass.TIMESTAMP

    @property
    def native_value(self):
        """Return the state of the sensor."""
        val = get_prop_value(self.aparatus_detail.tuProperties, 11, None)
        if val is None:
            return None
        return format_timestamp(val)


class FuelLevelSensor(GeneracEntity, SensorEntity):
    """Fuel level percentage for propane monitors and fuel-reporting generators."""

    entity_key = "fuel_level"

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = PERCENTAGE

    def __init__(
        self,
        coordinator: GeneracDataUpdateCoordinator,
        config_entry: ConfigEntry,
        device_id: str,
        item: Item,
    ) -> None:
        """Initialize the fuel level sensor and remember its device type."""
        super().__init__(coordinator, config_entry, device_id, item)
        self._device_type = item.apparatus.type

    @property
    def _effective_device_type(self) -> int | None:
        """Return current apparatus type, falling back to initial type when empty."""
        return (
            self.aparatus.type if self.aparatus.type is not None else self._device_type
        )

    @property
    def icon(self) -> str:
        """Return an icon appropriate for the device type."""
        if self._effective_device_type == DEVICE_TYPE_GENERATOR:
            return "mdi:fuel"
        return "mdi:propane-tank"

    @property
    def native_value(self):
        """Return the fuel level percentage."""
        if self._effective_device_type == DEVICE_TYPE_GENERATOR:
            return _generator_fuel_level(self.item)
        val = get_prop_value(
            self.aparatus_detail.tuProperties, _TU_PROP_FUEL_LEVEL, None
        )
        return _safe_float(val, "fuel_level")


class RemainingFuelSensor(GeneracEntity, SensorEntity):
    """Estimated remaining propane fuel volume in gallons."""

    entity_key = "remaining_fuel"

    _attr_device_class = SensorDeviceClass.VOLUME_STORAGE
    _attr_native_unit_of_measurement = UnitOfVolume.GALLONS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:propane-tank-outline"

    @property
    def native_value(self):
        """Return estimated remaining propane volume in gallons."""
        return _remaining_gallons(self.item)


class EstimatedRuntimeSensor(GeneracEntity, SensorEntity):
    """Estimated generator runtime remaining from stored propane fuel."""

    entity_key = "estimated_runtime"

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.HOURS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:timer-sand"

    @property
    def native_value(self):
        """Return estimated runtime remaining in hours."""
        remaining_gallons = _remaining_gallons(self.item)
        if remaining_gallons is None:
            return None
        burn_rate = _get_fuel_burn_rate(self.config_entry)
        return round(remaining_gallons / burn_rate, 1)


class SignalStrengthSensor(GeneracEntity, SensorEntity):
    """generac Sensor class."""

    entity_key = "signal_strength"

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:signal-cellular-2"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def native_value(self):
        """Return the state of the sensor."""
        return _safe_float(
            get_apparatus_property_value(self.item, "signalStrength"),
            "signal_strength",
        )


class DeviceBatteryLevelSensor(GeneracEntity, SensorEntity):
    """Battery level reported by the Mobile Link device."""

    entity_key = "device_battery_level"

    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def native_value(self):
        """Return the state of the sensor."""
        return _safe_float(
            get_apparatus_property_value(self.item, "batteryLevel"),
            "device_battery_level",
        )


class HoursUntilServiceSensor(GeneracEntity, SensorEntity):
    """Estimated runtime hours remaining until scheduled generator service."""

    entity_key = "hours_until_service"

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.HOURS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:wrench-clock"
    _attr_suggested_display_precision = 1

    @property
    def native_value(self):
        """Return remaining runtime hours until maintenance is due."""
        return self.coordinator.hours_until_service(self.device_id)

    @property
    def extra_state_attributes(self):
        """Include hours logged since the last maintenance baseline."""
        attrs = dict(super().extra_state_attributes)
        hours_since = self.coordinator.hours_since_service(self.device_id)
        if hours_since is None or isinstance(hours_since, (int, float)):
            attrs["hours_since_service"] = hours_since
        return attrs


_MAX_RECENT_EVENTS = 5
_MAX_EVENT_MESSAGE_LENGTH = 255


def _serialize_status_history_event(event: StatusHistoryEvent) -> dict[str, object]:
    """Convert a status history entry into a flat attribute dictionary."""
    message = event.message.strip() if isinstance(event.message, str) else None
    if message:
        message = message[:_MAX_EVENT_MESSAGE_LENGTH]
    return {
        "event_occurred": event.eventOccurred,
        "event_type": (
            _GENERATOR_STATUS_LABELS.get(event.type, "Unknown")
            if event.type is not None
            else None
        ),
        "event_type_code": event.type,
        "message": message or None,
        "error_code": event.eCode,
        "error_code_label": event.eCodeLabel,
    }


class LastEventSensor(GeneracEntity, SensorEntity):
    """Most recent generator status history event reported by Mobile Link."""

    entity_key = "last_event"

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:history"

    @property
    def _latest_event(self) -> StatusHistoryEvent | None:
        """Return the most recent status history event if present."""
        history = self.item.statusHistory
        if not history:
            return None
        return history[0]

    @property
    def native_value(self):
        """Return the latest event message, bounded to Home Assistant's limit."""
        event = self._latest_event
        if event is None:
            return None
        return _serialize_status_history_event(event)["message"]

    @property
    def extra_state_attributes(self):
        """Include structured metadata and recent history entries."""
        attrs = dict(super().extra_state_attributes)
        history = self.item.statusHistory
        if not history:
            return attrs
        bounded = history[:_MAX_RECENT_EVENTS]
        serialized = [_serialize_status_history_event(event) for event in bounded]
        latest = serialized[0]
        attrs["event_occurred"] = latest["event_occurred"]
        attrs["event_type"] = latest["event_type"]
        attrs["event_type_code"] = latest["event_type_code"]
        attrs["error_code"] = latest["error_code"]
        attrs["error_code_label"] = latest["error_code_label"]
        attrs["recent_events"] = serialized
        return attrs


_SCHEDULE_TYPE_PATTERNS: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (re.compile(r"\bschedule\s+a\b", re.IGNORECASE), "schedule_a", "Schedule A"),
    (re.compile(r"\bschedule\s+b\b", re.IGNORECASE), "schedule_b", "Schedule B"),
    (re.compile(r"\bschedule\s+c\b", re.IGNORECASE), "schedule_c", "Schedule C"),
    (
        re.compile(
            r"\binspect\w*\b.*\bbattery\b|\bbattery\b.*\binspect\w*\b", re.IGNORECASE
        ),
        "battery_inspection",
        "Battery Inspection",
    ),
)


def _classify_maintenance_type(raw_type: str | None) -> tuple[str | None, str | None]:
    """Classify a Mobile Link maintenance schedule type string into (key, label)."""
    if not isinstance(raw_type, str):
        return None, None
    cleaned = raw_type.strip()
    if not cleaned:
        return None, None
    for pattern, key, label in _SCHEDULE_TYPE_PATTERNS:
        if pattern.search(cleaned):
            return key, label
    return None, cleaned


def _parse_schedule_date(raw_date: str | None) -> date | None:
    """Parse an ISO date or UTC timestamp from Mobile Link into a date."""
    if not isinstance(raw_date, str):
        return None
    cleaned = raw_date.strip()
    if not cleaned:
        return None
    if cleaned[-1] in ("Z", "z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(cleaned).date()
    except ValueError:
        return None
    if parsed.year <= 1:
        return None
    return parsed


def _parse_schedule_hours(raw_hours: object) -> int | float | None:
    """Parse a maintenance schedule hours value into a non-negative number."""
    val = _safe_float(raw_hours, "maintenance_hours")
    if val is None or val < 0:
        return None
    if val.is_integer():
        return int(val)
    return val


def _should_replace_schedule_entry(
    existing_date: date | None,
    existing_record: dict[str, object],
    candidate_date: date | None,
    candidate_record: dict[str, object],
) -> bool:
    """Return True if candidate should replace an existing entry with the same key."""
    if candidate_date is not None:
        if existing_date is None or candidate_date < existing_date:
            return True
        if candidate_date == existing_date:
            return (
                existing_record["hours"] is None
                and candidate_record["hours"] is not None
            )
        return False
    return (
        existing_date is None
        and existing_record["hours"] is None
        and candidate_record["hours"] is not None
    )


def _normalize_maintenance_schedule(
    schedule: list[MaintenanceScheduleItem],
) -> tuple[
    list[dict[str, object]],
    tuple[date, dict[str, object]] | None,
    dict[str, dict[str, object]],
]:
    """Normalize schedule entries, find the earliest dated entry, and deduplicate by key."""
    normalized: list[dict[str, object]] = []
    soonest: tuple[date, str, str, dict[str, object]] | None = None
    best_by_key: dict[str, tuple[date | None, dict[str, object]]] = {}
    for entry in schedule:
        key, label = _classify_maintenance_type(entry.type)
        parsed_date = _parse_schedule_date(entry.date)
        parsed_hours = _parse_schedule_hours(entry.hours)
        raw_type = entry.type.strip() if isinstance(entry.type, str) else None
        record: dict[str, object] = {
            "key": key,
            "label": label,
            "type": raw_type or None,
            "date": parsed_date.isoformat() if parsed_date is not None else None,
            "hours": parsed_hours,
        }
        normalized.append(record)
        if parsed_date is not None:
            sort_key = (parsed_date, label or "", raw_type or "")
            if soonest is None or sort_key < soonest[:3]:
                soonest = (parsed_date, label or "", raw_type or "", record)
        if isinstance(key, str):
            existing = best_by_key.get(key)
            if existing is None or _should_replace_schedule_entry(
                existing[0], existing[1], parsed_date, record
            ):
                best_by_key[key] = (parsed_date, record)
    soonest_pair = (soonest[0], soonest[3]) if soonest is not None else None
    deduped = {k: rec for k, (_, rec) in best_by_key.items()}
    return normalized, soonest_pair, deduped


class NextMaintenanceDateSensor(GeneracEntity, SensorEntity):
    """Earliest official scheduled maintenance date reported by Mobile Link."""

    entity_key = "next_maintenance_date"

    _attr_device_class = SensorDeviceClass.DATE
    _attr_icon = "mdi:calendar-clock"

    @property
    def native_value(self) -> date | None:
        """Return the earliest scheduled maintenance date (including overdue items)."""
        schedule = self.item.maintenanceSchedule
        if not schedule:
            return None
        _, soonest, _ = _normalize_maintenance_schedule(schedule)
        return soonest[0] if soonest is not None else None

    @property
    def extra_state_attributes(self):
        """Include the next maintenance item details and full normalized schedule."""
        attrs = dict(super().extra_state_attributes)
        schedule = self.item.maintenanceSchedule
        if not schedule:
            return attrs
        normalized, soonest, best_by_key = _normalize_maintenance_schedule(schedule)
        if soonest is not None:
            next_item = soonest[1]
            attrs["next_maintenance_type"] = next_item["label"]
            attrs["next_maintenance_description"] = next_item["type"]
            attrs["next_maintenance_hours"] = next_item["hours"]
        else:
            attrs["next_maintenance_type"] = None
            attrs["next_maintenance_description"] = None
            attrs["next_maintenance_hours"] = None

        for key, entry in best_by_key.items():
            attrs[f"{key}_date"] = entry["date"]
            attrs[f"{key}_hours"] = entry["hours"]

        attrs["schedule"] = normalized
        return attrs


_RATED_POWER_PRIMARY_NAME_RE = re.compile(
    r"\b(?:rated\s+(?:power|output|kw|kva|wattage|capacity)|power\s+output|"
    r"generator\s+output|output\s+power|wattage|kw|kva)\b",
    re.IGNORECASE,
)
_RATED_POWER_SECONDARY_NAME_RE = re.compile(
    r"\b(?:rated|power|output|rating)\b", re.IGNORECASE
)
_EXCLUDED_POWER_NAME_RE = re.compile(
    r"\b(?:charger|heater|battery|starter|aux|auxiliary|block|fan|fuel)\b",
    re.IGNORECASE,
)
_RATED_POWER_KW_NAME_RE = re.compile(r"\bkw\b", re.IGNORECASE)
_STRICT_NUMBER_PATTERN = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_POWER_VALUE_RE = re.compile(
    rf"^\s*({_STRICT_NUMBER_PATTERN})\s*(kw|w)\s*$", re.IGNORECASE
)
_STRICT_PLAIN_NUMBER_RE = re.compile(rf"^\s*({_STRICT_NUMBER_PATTERN})\s*$")


def _rated_power_name_rank(name: object) -> int | None:
    """Return priority rank (0=primary, 1=secondary) for rated-power attribute names."""
    if not isinstance(name, str) or _EXCLUDED_POWER_NAME_RE.search(name):
        return None
    if _RATED_POWER_PRIMARY_NAME_RE.search(name):
        return 0
    if _RATED_POWER_SECONDARY_NAME_RE.search(name):
        return 1
    return None


def _parse_rated_power_kw(
    specs: ApparatusInfo | None,
) -> tuple[float | None, str | None]:
    """Parse rated output in kW from specifications attributes.

    Returns `(kw_value, raw_output_text)`. Values in kVA, ranges, or other
    non-kW formats return `(None, raw_output_text)` so `SensorDeviceClass.POWER`
    sensors never emit a non-numeric or mislabeled value.
    """
    if specs is None or not specs.attributes:
        return None, None

    candidates: list[tuple[int, object]] = []
    for attr in specs.attributes:
        rank = _rated_power_name_rank(attr.name)
        if rank is not None:
            candidates.append((rank, attr))
    candidates.sort(key=lambda item: item[0])

    fallback_raw: str | None = None
    fallback_rank: int | None = None
    for rank, attr in candidates:
        # Once a higher-priority rated-power attribute matched with a non-kW
        # format (e.g. "20 kVA"), do not let lower-priority attributes override it.
        if fallback_rank is not None and rank > fallback_rank:
            break
        raw_val = attr.value
        if raw_val is None or isinstance(raw_val, (bool, dict, list)):
            continue
        is_kw_named = bool(_RATED_POWER_KW_NAME_RE.search(attr.name))
        if isinstance(raw_val, (int, float)):
            if is_kw_named:
                val = float(raw_val)
                if math.isfinite(val) and val > 0:
                    return val, str(raw_val)
            continue

        raw_str = str(raw_val).strip()
        if not raw_str:
            continue
        bounded_raw = raw_str[:_MAX_PROPERTY_TEXT_LENGTH]

        match = _POWER_VALUE_RE.match(raw_str)
        if match is not None:
            num = _safe_float(match.group(1).replace(",", ""), "rated_power")
            if num is not None and num > 0:
                unit = match.group(2).lower()
                kw = num if unit == "kw" else round(num / 1000.0, 3)
                if kw > 0:
                    return kw, bounded_raw

        if is_kw_named and _STRICT_PLAIN_NUMBER_RE.match(raw_str):
            num = _safe_float(raw_str.replace(",", ""), "rated_power")
            if num is not None and num > 0:
                return num, bounded_raw

        if fallback_raw is None:
            fallback_raw = bounded_raw
            fallback_rank = rank

    return None, fallback_raw


class RatedPowerSensor(GeneracEntity, SensorEntity):
    """Generator rated power output from Mobile Link specifications."""

    entity_key = "rated_power"

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_device_class = SensorDeviceClass.POWER
    _attr_native_unit_of_measurement = UnitOfPower.KILO_WATT
    _attr_icon = "mdi:flash"

    @property
    def native_value(self) -> float | None:
        """Return the generator's rated output in kilowatts."""
        kw, _ = _parse_rated_power_kw(self.item.specifications)
        return kw

    @property
    def extra_state_attributes(self):
        """Include specification metadata alongside rated output."""
        attrs = dict(super().extra_state_attributes)
        specs = self.item.specifications
        if specs is None:
            return attrs
        _, raw_output = _parse_rated_power_kw(specs)
        if raw_output is not None:
            attrs["rated_output"] = raw_output
        if isinstance(specs.productType, str) and specs.productType.strip():
            attrs["product_type"] = specs.productType.strip()[
                :_MAX_PROPERTY_TEXT_LENGTH
            ]
        if isinstance(specs.description, str) and specs.description.strip():
            attrs["description"] = specs.description.strip()[:_MAX_PROPERTY_TEXT_LENGTH]
        return attrs


class WarrantyExpirationSensor(GeneracEntity, SensorEntity):
    """Generator warranty expiration date from Mobile Link."""

    entity_key = "warranty_expiration"

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_device_class = SensorDeviceClass.DATE
    _attr_icon = "mdi:shield-check-outline"

    @property
    def native_value(self) -> date | None:
        """Return the warranty expiration date."""
        warranty = self.item.warranty
        if warranty is None:
            return None
        return _parse_schedule_date(warranty.expirationDate)

    @property
    def extra_state_attributes(self):
        """Include warranty description, start date, and duration."""
        attrs = dict(super().extra_state_attributes)
        warranty = self.item.warranty
        if warranty is None:
            return attrs
        description = (
            warranty.description.strip()[:_MAX_PROPERTY_TEXT_LENGTH]
            if isinstance(warranty.description, str) and warranty.description.strip()
            else None
        )
        start_date = _parse_schedule_date(warranty.startDate)
        duration = (
            warranty.duration.strip()[:_MAX_PROPERTY_TEXT_LENGTH]
            if isinstance(warranty.duration, str) and warranty.duration.strip()
            else None
        )
        attrs["description"] = description
        attrs["start_date"] = start_date.isoformat() if start_date is not None else None
        attrs["duration"] = duration
        return attrs


def _clean_int(val: object) -> int | None:
    """Return `val` if it is a non-boolean integer, otherwise None."""
    if isinstance(val, int) and not isinstance(val, bool):
        return val
    return None


def _clean_scalar(val: object) -> int | float | str | None:
    """Return a JSON-safe scalar (int, finite float, or bounded non-empty str)."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        return val if math.isfinite(val) else None
    if isinstance(val, str):
        cleaned = val.strip()
        return cleaned[:_MAX_PROPERTY_TEXT_LENGTH] if cleaned else None
    return None


class ExerciseScheduleSensor(GeneracEntity, SensorEntity):
    """Configured generator exercise schedule reported by Mobile Link."""

    entity_key = "exercise_schedule"

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.ENUM
    options = ["weekly", "biweekly", "monthly", "not_set"]
    _attr_icon = "mdi:calendar-sync"

    @property
    def native_value(self) -> str | None:
        """Return the exercise schedule interval enum key, or None if unavailable."""
        schedule = self.item.exerciseSchedule
        if schedule is None:
            return None
        if schedule.scheduleIsSet is False:
            return "not_set"
        if schedule.scheduleIsSet is not True:
            return None
        interval = _clean_int(schedule.interval)
        if interval is None:
            return None
        return _EXERCISE_INTERVAL_KEYS.get(interval)

    @property
    def extra_state_attributes(self):
        """Include raw exercise schedule parameters reported by Mobile Link."""
        attrs = dict(super().extra_state_attributes)
        schedule = self.item.exerciseSchedule
        if schedule is None:
            return attrs
        interval = _clean_int(schedule.interval)
        day = _clean_int(schedule.day)
        time_utc = _clean_scalar(schedule.timeUtc)
        attrs["schedule_is_set"] = (
            schedule.scheduleIsSet if isinstance(schedule.scheduleIsSet, bool) else None
        )
        attrs["interval"] = (
            _EXERCISE_INTERVAL_KEYS.get(interval) if interval is not None else None
        )
        attrs["interval_code"] = interval
        attrs["day"] = day
        attrs["time_utc"] = time_utc if isinstance(time_utc, str) else None
        time_zone_offset = _clean_scalar(schedule.timeZoneOffset)
        if time_zone_offset is not None:
            attrs["time_zone_offset"] = time_zone_offset
        duration = _clean_scalar(schedule.duration)
        if duration is not None:
            attrs["duration"] = duration
        if isinstance(schedule.lowSpeedEnabled, bool):
            attrs["low_speed_enabled"] = schedule.lowSpeedEnabled
        if isinstance(schedule.smartExerciseEnabled, bool):
            attrs["smart_exercise_enabled"] = schedule.smartExerciseEnabled
        transfer_interval = _clean_int(schedule.transferInterval)
        if transfer_interval is not None:
            attrs["transfer_interval"] = _TRANSFER_INTERVAL_KEYS.get(transfer_interval)
            attrs["transfer_interval_code"] = transfer_interval
        return attrs

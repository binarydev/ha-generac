from dataclasses import dataclass
from enum import IntEnum
from typing import Optional


class ApparatusType(IntEnum):
    """Mobile Link apparatus type identifiers."""

    GENERATOR = 0
    INDUSTRIAL_GENERATOR = 1
    FUEL_TANK = 2
    PORTABLE_BATTERY = 3
    PORTABLE_GENERATOR = 4
    PORTABLE_INVERTER = 5
    VEHICLE_CHARGER = 6
    THERMOSTAT = 7
    EV_CHARGER = 8


class ApparatusStatus(IntEnum):
    """Mobile Link generator status codes."""

    UNKNOWN = 0
    READY = 1
    RUNNING = 2
    EXERCISING = 3
    WARNING = 4
    FAULT = 5
    COMMS_ISSUE = 6
    DISCONNECTED = 7
    SWITCHED_OFF = 8
    SERVICE_MODE = 9


class ApparatusPropertyType(IntEnum):
    """Property type codes on top-level Apparatus objects."""

    GENERAL = 0
    CONNECTION_TYPE = 1
    SUBSCRIPTION = 2
    DEVICE = 3
    GROUP = 4


class ApparatusDetailsPropertyType(IntEnum):
    """Property type codes on ApparatusDetail objects."""

    HOURS_OF_PROTECTION = 32
    BATTERY_VOLTAGE = 70
    ENGINE_HOURS = 71
    FUEL_LEVEL = 74
    FUEL_TYPE = 88
    EXERCISE_MINUTES = 95
    OIL_LEVEL = 130
    SERVICE_SCHEDULE_C_REMAINING_HOURS = 134
    SERVICE_SCHEDULE_C_MAINTENANCE_DATE = 135
    WIFI_NAME = 136
    G3_FIRMWARE_VERSION = 137
    WIFI_STATION_STATUS = 138


class GeneratorFuelType(IntEnum):
    """Mobile Link generator fuel type codes (detail property 88)."""

    LIQUID_PROPANE = 0
    NATURAL_GAS = 1
    DIESEL = 2


class ExerciseInterval(IntEnum):
    """Mobile Link generator exercise interval codes."""

    WEEKLY = 0
    BIWEEKLY = 1
    MONTHLY = 2


class GeneratorTransferInterval(IntEnum):
    """Mobile Link generator transfer switch test interval codes."""

    NEVER = 0
    THREE_MONTHS = 1
    SIX_MONTHS = 2
    TWELVE_MONTHS = 3


class SubscriptionType(IntEnum):
    """Mobile Link subscription tier identifiers."""

    NONE = 0
    FREE = 1
    PAID = 2
    MANAGED = 3


class SubscriptionStatus(IntEnum):
    """Mobile Link subscription status codes."""

    INACTIVE = 0
    ACTIVE = 1
    PENDING_CANCELLATION = 2
    PENDING_TERMINATION = 3
    SUSPENDED = 4
    CANCELLED = 5
    TERMINATED = 6
    PENDING_SUSPENSION = 7


@dataclass
class SelfAssertedResponse:
    status: Optional[str]
    errorCode: Optional[str]
    message: Optional[str]


@dataclass
class Locale:
    lang: Optional[str]


@dataclass
class XhrSettings:
    retryEnabled: Optional[bool]
    retryMaxAttempts: Optional[int]
    retryDelay: Optional[int]
    retryExponent: Optional[int]
    retryOn: Optional[list[str]]


@dataclass
class SignInConfig:
    remoteResource: Optional[str]
    retryLimit: Optional[int]
    trimSpacesInPassword: Optional[bool]
    api: Optional[str]
    csrf: Optional[str]
    transId: Optional[str]
    pageViewId: Optional[str]
    suppressElementCss: Optional[bool]
    isPageViewIdSentWithHeader: Optional[bool]
    allowAutoFocusOnPasswordField: Optional[bool]
    pageMode: Optional[int]
    config: dict[str, Optional[str]]
    hosts: dict[str, Optional[str]]
    locale: Optional[Locale]
    xhrSettings: Optional[XhrSettings]


@dataclass
class ApparatusProperty:
    name: Optional[str] = None
    value: Optional[str | int | float | dict | list] = None
    type: Optional[int | str] = None


@dataclass
class ApparatusAttribute:
    name: Optional[str] = None
    value: Optional[str | int | float | dict | list] = None
    type: Optional[int | str] = None


@dataclass
class ApparatusInfo:
    apparatusId: Optional[int] = None
    apparatusName: Optional[str] = None
    productType: Optional[str] = None
    description: Optional[str] = None
    properties: Optional[list[ApparatusProperty]] = None
    attributes: Optional[list[ApparatusAttribute]] = None


@dataclass
class ApparatusWarranty:
    """Warranty details returned by `/Apparatus/{apparatusId}/warranty`."""

    number: Optional[str | int] = None
    description: Optional[str] = None
    startDate: Optional[str] = None
    expirationDate: Optional[str] = None
    duration: Optional[str] = None
    lastUpdated: Optional[str] = None


@dataclass
class Weather:
    @dataclass
    class Temperature:
        value: Optional[float]
        unit: Optional[str]
        unitType: Optional[int]

    temperature: Optional[Temperature]
    iconCode: Optional[int]


@dataclass()
class Apparatus:
    apparatusId: Optional[int] = None
    serialNumber: Optional[str] = None
    name: Optional[str] = None
    type: Optional[int] = None
    localizedAddress: Optional[str] = None
    materialDescription: Optional[str] = None
    heroImageUrl: Optional[str] = None
    apparatusStatus: Optional[int] = None
    isConnected: Optional[bool] = None
    isConnecting: Optional[bool] = None
    showWarning: Optional[bool] = None
    weather: Optional[Weather] = None
    preferredDealerName: Optional[str] = None
    preferredDealerPhone: Optional[str] = None
    preferredDealerEmail: Optional[str] = None
    isDealerManaged: Optional[bool] = None
    isDealerUnmonitored: Optional[bool] = None
    modelNumber: Optional[str] = None
    panelId: Optional[str] = None

    @dataclass
    class Property:
        name: Optional[str]

        @dataclass
        class Value:
            type: Optional[int]
            status: Optional[int | str]
            isLegacy: Optional[bool]
            isRunning: Optional[bool]
            deviceId: Optional[str]
            deviceType: Optional[str]
            signalStrength: Optional[str]
            batteryLevel: Optional[str]

        value: Optional[Value | list | str | int]
        type: Optional[int]

    properties: Optional[list[Property]] = None


@dataclass
class Address:
    """generated source for class Address"""

    line1: Optional[str]
    line2: Optional[str]
    city: Optional[str]
    region: Optional[str]
    country: Optional[str]
    postalCode: Optional[str]


@dataclass
class Subscription:
    """generated source for class Subscription"""

    type: Optional[int]
    status: Optional[int]
    isLegacy: Optional[bool]
    isDunning: Optional[bool]


@dataclass
class ApparatusDetail:
    @dataclass
    class Property:
        name: Optional[str]
        value: Optional[str | int | float | dict]
        type: Optional[int | str]

    @dataclass
    class ProductInfo:
        name: Optional[str]
        value: Optional[str]
        type: Optional[int]

    apparatusId: Optional[int] = None
    name: Optional[str] = None
    serialNumber: Optional[str] = None
    apparatusClassification: Optional[int] = None
    panelId: Optional[str] = None
    activationDate: Optional[str] = None
    deviceType: Optional[str] = None
    deviceSsid: Optional[str] = None
    shortDeviceId: Optional[str] = None
    apparatusStatus: Optional[int] = None
    heroImageUrl: Optional[str] = None
    statusLabel: Optional[str] = None
    statusText: Optional[str] = None
    eCodeLabel: Optional[str] = None
    weather: Optional[Weather] = None
    isConnected: Optional[bool] = None
    isConnecting: Optional[bool] = None
    showWarning: Optional[bool] = None
    hasMaintenanceAlert: Optional[bool] = None
    lastSeen: Optional[str] = None
    connectionTimestamp: Optional[str] = None
    address: Optional[Address] = None
    properties: Optional[list[Property]] = None
    tuProperties: Optional[list[Property]] = None
    subscription: Optional[Subscription] = None
    enrolledInVpp: Optional[bool] = None
    hasActiveVppEvent: Optional[bool] = None
    productInfo: Optional[list[Property]] = None
    hasDisconnectedNotificationsOn: Optional[bool] = None


@dataclass
class StatusHistoryEvent:
    """Single status history entry returned by `/Apparatus/statusHistory`."""

    eventOccurred: Optional[str] = None
    type: Optional[int] = None
    message: Optional[str] = None
    eCode: Optional[int] = None
    eCodeLabel: Optional[str] = None


@dataclass
class MaintenanceScheduleItem:
    """Single maintenance schedule entry returned by `/Apparatus/maintenanceDetails`."""

    type: Optional[str] = None
    date: Optional[str] = None
    hours: Optional[str | int | float] = None


@dataclass
class ExerciseSchedule:
    """Exercise schedule returned by `/Apparatus/exercise/{apparatusId}`."""

    apparatusId: Optional[int] = None
    apparatusName: Optional[str] = None
    apparatusPanelId: Optional[str | int] = None
    apparatusStatus: Optional[int] = None
    isConnected: Optional[bool] = None
    scheduleIsSet: Optional[bool] = None
    interval: Optional[int] = None
    day: Optional[int] = None
    timeUtc: Optional[str] = None
    timeZoneOffset: Optional[int | float | str] = None
    statusLabel: Optional[str] = None
    duration: Optional[int | float | str] = None
    lowSpeedEnabled: Optional[bool] = None
    smartExerciseEnabled: Optional[bool] = None
    transferInterval: Optional[int] = None


@dataclass
class Item:
    apparatus: Apparatus
    apparatusDetail: ApparatusDetail
    empty: bool = False
    statusHistory: Optional[list[StatusHistoryEvent]] = None
    maintenanceSchedule: Optional[list[MaintenanceScheduleItem]] = None
    exerciseSchedule: Optional[ExerciseSchedule] = None
    specifications: Optional[ApparatusInfo] = None
    warranty: Optional[ApparatusWarranty] = None

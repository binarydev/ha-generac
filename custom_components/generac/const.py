"""Constants for generac."""
from .models import ApparatusType

# Base component constants
NAME = "generac"
DOMAIN = "generac"
DOMAIN_DATA = f"{DOMAIN}_data"
VERSION = "0.8.0"

ATTRIBUTION = (
    "Data provided by https://app.mobilelinkgen.com/api. "
    "This is reversed engineered. Heavily inspired by "
    "https://github.com/digitaldan/openhab-addons/blob/generac-2.0/bundles/org.openhab.binding.generacmobilelink/README.md"
)
ISSUE_URL = "https://github.com/binarydev/ha-generac/issues"

# Device types (matches Mobile Link ApparatusType enum)
DEVICE_TYPE_GENERATOR = ApparatusType.GENERATOR
DEVICE_TYPE_INDUSTRIAL_GENERATOR = ApparatusType.INDUSTRIAL_GENERATOR
# Kept for backwards compatibility; type 1 is IndustrialGenerator in Mobile Link.
DEVICE_TYPE_UNKNOWN = DEVICE_TYPE_INDUSTRIAL_GENERATOR
DEVICE_TYPE_PROPANE_MONITOR = ApparatusType.FUEL_TANK
DEVICE_NAME_LIST = [
    "Generator",
    "Industrial Generator",
    "Propane Tank",
    "Portable Battery",
    "Portable Generator",
    "Portable Inverter",
    "Vehicle Charger",
    "Thermostat",
    "EV Charger",
]

# Allowlisted device types
ALLOWED_DEVICES = [DEVICE_TYPE_GENERATOR, DEVICE_TYPE_PROPANE_MONITOR]

# Defaults
DEFAULT_NAME = DOMAIN
# 900 s = 15 min. Generac's cloud doesn't push very often (~minutes
# between updates) and the API is rate-limited per-account, so polling
# faster than this provides little benefit and risks hitting their
# throttles.
DEFAULT_SCAN_INTERVAL = 900
DEFAULT_ACTIVE_SCAN_INTERVAL = 120
ACTIVE_COOLDOWN_SECONDS = 300
DEFAULT_BOOST_DURATION_MINUTES = 30
STATUS_HISTORY_MIN_INTERVAL_SECONDS = 900
MAINTENANCE_DETAILS_MIN_INTERVAL_SECONDS = 6 * 60 * 60
EXERCISE_SCHEDULE_MIN_INTERVAL_SECONDS = 6 * 60 * 60
SPECIFICATIONS_MIN_INTERVAL_SECONDS = 24 * 60 * 60
WARRANTY_MIN_INTERVAL_SECONDS = 24 * 60 * 60
DEFAULT_FUEL_BURN_RATE = 2.2
SERVICE_BOOST_POLLING = "boost_polling"

# Platforms
BINARY_SENSOR = "binary_sensor"
SENSOR = "sensor"
WEATHER = "weather"
IMAGE = "image"
BUTTON = "button"
PLATFORMS = [BINARY_SENSOR, SENSOR, WEATHER, IMAGE, BUTTON]

# Readiness & maintenance defaults
DEFAULT_SERVICE_INTERVAL_HOURS = 100
# 16 days covers weekly & biweekly exercise schedules with a grace buffer;
# 0 disables missed-exercise alerts.
DEFAULT_EXERCISE_INTERVAL_DAYS = 16
DEFAULT_LOW_BATTERY_THRESHOLD = 12.2

# Configuration labels
CONF_ENABLED = "enabled"
CONF_USERNAME = "username"
CONF_PASSWORD = "password"
# One-time MFA code (SMS / authenticator app / email) collected in the
# second config-flow step when Auth0 demands it.
CONF_MFA_CODE = "mfa_code"
# Credentials: refresh token + DPoP private key (stored as PKCS8 PEM).
# These two values together are the credential — losing either invalidates
# the entry and forces reauth.
CONF_REFRESH_TOKEN = "refresh_token"
CONF_DPOP_PEM = "dpop_pem"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_ACTIVE_SCAN_INTERVAL = "active_scan_interval"
CONF_FUEL_BURN_RATE = "fuel_burn_rate"
CONF_SERVICE_INTERVAL_HOURS = "service_interval_hours"
CONF_EXERCISE_INTERVAL_DAYS = "exercise_interval_days"
CONF_LOW_BATTERY_THRESHOLD = "low_battery_threshold"
# Opt-in: keep the password in entry.data so an expired refresh token can be
# replaced by a silent re-login instead of a manual reauth.
CONF_REMEMBER_PASSWORD = "remember_password"
# Unix timestamp of the login that minted the current refresh token.
CONF_TOKEN_ISSUED_AT = "token_issued_at"

# Generac's Auth0 tenant caps refresh tokens at an absolute lifetime of
# ~90 days (observed: invalid_grant 90 days after login despite refreshing
# every 2 h). Using the token does not extend it; only a fresh login does.
REFRESH_TOKEN_LIFETIME_DAYS = 90
# Raise a Repairs warning this many days before the expected expiry when
# there is no stored password to re-login with.
REFRESH_TOKEN_WARN_DAYS = 10

# Options
bool_opts = {}
for p in PLATFORMS:
    bool_opts[p] = {"type": bool, "default": True}
CONF_OPTIONS = {
    **bool_opts,
    CONF_SCAN_INTERVAL: {"type": int, "default": DEFAULT_SCAN_INTERVAL},
    CONF_ACTIVE_SCAN_INTERVAL: {"type": int, "default": DEFAULT_ACTIVE_SCAN_INTERVAL},
    CONF_FUEL_BURN_RATE: {"type": float, "default": DEFAULT_FUEL_BURN_RATE},
    CONF_SERVICE_INTERVAL_HOURS: {
        "type": int,
        "default": DEFAULT_SERVICE_INTERVAL_HOURS,
    },
    CONF_EXERCISE_INTERVAL_DAYS: {
        "type": int,
        "default": DEFAULT_EXERCISE_INTERVAL_DAYS,
    },
    CONF_LOW_BATTERY_THRESHOLD: {
        "type": float,
        "default": DEFAULT_LOW_BATTERY_THRESHOLD,
    },
}

STARTUP_MESSAGE = f"""
-------------------------------------------------------------------
{NAME}
Version: {VERSION}
This is a custom integration!
If you have any issues with this you need to open an issue here:
{ISSUE_URL}
-------------------------------------------------------------------
"""


API_BASE = "https://app.mobilelinkgen.com/api/v6"

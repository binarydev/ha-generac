"""Upgrade compatibility: existing entity registry entries must be reused.

The unique_id suffixes below are copied from the integration as released
before friendly names (each entity's old technical name was
``generac_<device_id>_<suffix>``). An upgrade must match every one of them,
so that no entity is orphaned and no ``_2`` duplicate is created.
"""
from unittest.mock import patch

import pytest
from custom_components.generac.auth import DPoPKey
from custom_components.generac.const import CONF_DPOP_PEM
from custom_components.generac.const import CONF_REFRESH_TOKEN
from custom_components.generac.const import CONF_USERNAME
from custom_components.generac.const import DOMAIN
from custom_components.generac.models import Apparatus
from custom_components.generac.models import ApparatusAttribute
from custom_components.generac.models import ApparatusDetail
from custom_components.generac.models import ApparatusInfo
from custom_components.generac.models import ApparatusProperty
from custom_components.generac.models import ApparatusWarranty
from custom_components.generac.models import Item
from custom_components.generac.models import MaintenanceScheduleItem
from custom_components.generac.models import Subscription
from dacite import from_dict
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

ENTRY_ID = "entry1"
GENERATOR_ID = "12345"
PROPANE_ID = "67890"

HISTORICAL_SUFFIXES = {
    GENERATOR_ID: {
        "sensor": [
            "status",
            "run_time",
            "protection_time",
            "activation_date",
            "last_seen",
            "connection_time",
            "battery_voltage",
            "device_type",
            "dealer_email",
            "dealer_name",
            "dealer_phone",
            "address",
            "status_text",
            "status_label",
            "serial_number",
            "model_number",
            "device_ssid",
            "panel_id",
            "signal_strength",
            "outdoor_temperature",
        ],
        "binary_sensor": [
            "is_connected",
            "is_connecting",
            "has_maintenance_alert",
            "show_warning",
        ],
        "weather": ["weather"],
        "image": ["hero_image"],
    },
    PROPANE_ID: {
        "sensor": [
            "status",
            "capacity",
            "fuel_level",
            "fuel_type",
            "orientation",
            "last_reading",
            "battery_level",
            "address",
            "device_type",
        ],
        "binary_sensor": [
            "is_connected",
            "is_connecting",
            "has_maintenance_alert",
            "show_warning",
        ],
    },
}

# Entities this change adds for the fixture payloads below.
NEW_SUFFIXES = {
    GENERATOR_ID: {
        "sensor": [
            "exercise_minutes",
            "error_code",
            "hours_until_service",
            "next_maintenance_date",
            "exercise_schedule",
            "last_event",
            "rated_power",
            "warranty_expiration",
        ],
        "binary_sensor": ["missed_exercise"],
        "button": [
            "reset_service_timer",
            "clear_maintenance_alert",
            "boost_polling",
        ],
    },
    PROPANE_ID: {
        "sensor": [
            "signal_strength",
            "device_battery_level",
            "remaining_fuel",
            "estimated_runtime",
        ]
    },
}


def _weather() -> dict:
    return {
        "temperature": {"value": 71.0, "unit": "F", "unitType": 1},
        "iconCode": 1,
    }


def _generator() -> Item:
    return Item(
        from_dict(
            Apparatus,
            {
                "apparatusId": int(GENERATOR_ID),
                "name": "Generator",
                "type": 0,
                "serialNumber": "SN-1",
                "modelNumber": "G-1",
                "panelId": "P-1",
                "localizedAddress": "1 Main St",
                "weather": _weather(),
                "properties": [
                    {
                        "name": "Wi-Fi",
                        "type": 3,
                        "value": {"type": 3, "signalStrength": "75%"},
                    }
                ],
            },
        ),
        from_dict(
            ApparatusDetail,
            {
                "apparatusId": int(GENERATOR_ID),
                "name": "Generator",
                "apparatusStatus": 1,
                "deviceType": "wifi",
                "heroImageUrl": "https://example.invalid/hero.png",
                "weather": _weather(),
                "isConnected": True,
                "isConnecting": False,
                "hasMaintenanceAlert": False,
                "showWarning": False,
                "properties": [
                    {"name": "Battery Voltage", "value": "13.4", "type": 70},
                    {"name": "Run Hours", "value": "120.5", "type": 71},
                    {"name": "Protection Time", "value": "4000", "type": 32},
                    {"name": "Exercise Duration", "value": "12", "type": 95},
                ],
            },
        ),
    )


def _propane() -> Item:
    return Item(
        from_dict(
            Apparatus,
            {
                "apparatusId": int(PROPANE_ID),
                "name": "Propane Tank",
                "type": 2,
                "localizedAddress": "1 Main St",
                "properties": [
                    {
                        "name": "Tank Monitor",
                        "type": 3,
                        "value": {
                            "status": "Online",
                            "signalStrength": "60",
                            "batteryLevel": "80%",
                        },
                    }
                ],
            },
        ),
        from_dict(
            ApparatusDetail,
            {
                "apparatusId": int(PROPANE_ID),
                "name": "Propane Tank",
                "deviceType": "lte-tankutility-v2",
                "isConnected": True,
                "tuProperties": [
                    {"name": "Fuel Type", "value": "Propane", "type": 0},
                    {"name": "Capacity", "value": 500, "type": 1},
                    {"name": "Orientation", "value": "Horizontal", "type": 2},
                    {"name": "Fuel Level", "value": "45%", "type": 9},
                    {
                        "name": "Last Reading",
                        "value": "2026-07-01T12:00:00Z",
                        "type": 11,
                    },
                    {"name": "Battery", "value": "Good", "type": 17},
                ],
            },
        ),
    )


def _unique_id(device_id: str, suffix: str) -> str:
    return f"{ENTRY_ID}_{device_id}_generac_{device_id}_{suffix}"


async def test_upgrade_reuses_every_existing_registry_entry(hass: HomeAssistant):
    """Entities registered by the old naming scheme keep their IDs on upgrade."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id=ENTRY_ID,
        unique_id="user@example.com",
        data={
            CONF_USERNAME: "user@example.com",
            CONF_REFRESH_TOKEN: "rt",
            CONF_DPOP_PEM: DPoPKey.generate().to_pem_str(),
        },
    )
    entry.add_to_hass(hass)

    registry = er.async_get(hass)
    historical: dict[str, str] = {}
    for device_id, platforms in HISTORICAL_SUFFIXES.items():
        for platform, suffixes in platforms.items():
            for suffix in suffixes:
                reg_entry = registry.async_get_or_create(
                    platform,
                    DOMAIN,
                    _unique_id(device_id, suffix),
                    config_entry=entry,
                    suggested_object_id=f"generac_{device_id}_{suffix}",
                )
                historical[reg_entry.unique_id] = reg_entry.entity_id

    data = {GENERATOR_ID: _generator(), PROPANE_ID: _propane()}
    with patch(
        "custom_components.generac.api.GeneracApiClient.async_get_data",
        return_value=data,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    entries = er.async_entries_for_config_entry(registry, ENTRY_ID)
    by_unique_id = {e.unique_id: e for e in entries}

    expected_new = {
        _unique_id(device_id, suffix)
        for device_id, platforms in NEW_SUFFIXES.items()
        for suffixes in platforms.values()
        for suffix in suffixes
    }
    # Nothing duplicated, nothing unexpected: only the genuinely new sensors.
    assert set(by_unique_id) == set(historical) | expected_new
    assert not [e.entity_id for e in entries if e.entity_id.endswith("_2")]

    for unique_id, entity_id in historical.items():
        # Same registry entry, same entity_id, and actually provided again
        # (not a restored orphan).
        assert by_unique_id[unique_id].entity_id == entity_id
        state = hass.states.get(entity_id)
        assert state is not None, entity_id
        assert not state.attributes.get("restored"), entity_id

    # Display names now read "<device name> <label>".
    status = hass.states.get(f"sensor.generac_{GENERATOR_ID}_status")
    assert status.attributes["friendly_name"] == "Generator Status"
    assert status.state == "ready"
    last_reading = hass.states.get(f"sensor.generac_{PROPANE_ID}_last_reading")
    assert last_reading.attributes["friendly_name"] == "Propane Tank Last Reading"
    assert last_reading.state == "2026-07-01T12:00:00+00:00"

    # Numeric percentages and the new sensors, attached to the right device.
    assert hass.states.get(f"sensor.generac_{GENERATOR_ID}_signal_strength").state == (
        "75.0"
    )
    assert hass.states.get(f"sensor.generac_{PROPANE_ID}_fuel_level").state == "45.0"
    new_ids = {
        unique_id: by_unique_id[unique_id].entity_id for unique_id in expected_new
    }
    assert new_ids == {
        _unique_id(GENERATOR_ID, "exercise_minutes"): (
            "sensor.generator_exercise_duration"
        ),
        _unique_id(GENERATOR_ID, "hours_until_service"): (
            "sensor.generator_hours_until_service"
        ),
        _unique_id(GENERATOR_ID, "next_maintenance_date"): (
            "sensor.generator_next_scheduled_maintenance"
        ),
        _unique_id(GENERATOR_ID, "exercise_schedule"): (
            "sensor.generator_exercise_schedule"
        ),
        _unique_id(GENERATOR_ID, "last_event"): "sensor.generator_last_event",
        _unique_id(GENERATOR_ID, "rated_power"): "sensor.generator_rated_power",
        _unique_id(
            GENERATOR_ID, "warranty_expiration"
        ): "sensor.generator_warranty_expiration",
        _unique_id(GENERATOR_ID, "missed_exercise"): (
            "binary_sensor.generator_missed_exercise"
        ),
        _unique_id(GENERATOR_ID, "reset_service_timer"): (
            "button.generator_reset_maintenance_timer"
        ),
        _unique_id(GENERATOR_ID, "clear_maintenance_alert"): (
            "button.generator_clear_maintenance_alert"
        ),
        _unique_id(GENERATOR_ID, "boost_polling"): (
            "button.generator_outage_boost_poll"
        ),
        _unique_id(GENERATOR_ID, "error_code"): "sensor.generator_error_code",
        _unique_id(
            PROPANE_ID, "signal_strength"
        ): "sensor.propane_tank_signal_strength",
        _unique_id(PROPANE_ID, "device_battery_level"): (
            "sensor.propane_tank_device_battery_level"
        ),
        _unique_id(PROPANE_ID, "remaining_fuel"): "sensor.propane_tank_remaining_fuel",
        _unique_id(
            PROPANE_ID, "estimated_runtime"
        ): "sensor.propane_tank_estimated_runtime_remaining",
    }
    assert hass.states.get("sensor.generator_exercise_duration").state == "12.0"
    assert hass.states.get("sensor.generator_hours_until_service").state == "100.0"
    assert (
        hass.states.get("sensor.generator_next_scheduled_maintenance").state
        == "unknown"
    )
    # Disabled-by-default diagnostic sensors are registered but disabled.
    for disabled_key in ("rated_power", "warranty_expiration"):
        reg_entry = by_unique_id[_unique_id(GENERATOR_ID, disabled_key)]
        assert reg_entry.disabled_by == er.RegistryEntryDisabler.INTEGRATION
        assert hass.states.get(reg_entry.entity_id) is None
    assert hass.states.get("binary_sensor.generator_missed_exercise").state == "off"
    assert (
        hass.states.get("button.generator_reset_maintenance_timer").state == "unknown"
    )
    assert (
        hass.states.get("button.generator_clear_maintenance_alert").state == "unknown"
    )
    assert hass.states.get("button.generator_outage_boost_poll").state == "unknown"
    assert hass.states.get("sensor.generator_error_code").state == "unknown"
    assert hass.states.get("sensor.propane_tank_signal_strength").state == "60.0"
    assert hass.states.get("sensor.propane_tank_device_battery_level").state == "80.0"
    remaining_state = hass.states.get("sensor.propane_tank_remaining_fuel")
    assert remaining_state.attributes["unit_of_measurement"] == "L"
    assert float(remaining_state.state) == pytest.approx(225.0 * 3.785411784)
    assert (
        hass.states.get("sensor.propane_tank_estimated_runtime_remaining").state
        == "102.3"
    )

    devices = {e.unique_id: e.device_id for e in entries}
    assert (
        devices[_unique_id(GENERATOR_ID, "exercise_minutes")]
        == devices[_unique_id(GENERATOR_ID, "status")]
    )
    assert (
        devices[_unique_id(GENERATOR_ID, "hours_until_service")]
        == devices[_unique_id(GENERATOR_ID, "status")]
    )
    assert (
        devices[_unique_id(GENERATOR_ID, "next_maintenance_date")]
        == devices[_unique_id(GENERATOR_ID, "status")]
    )
    assert (
        devices[_unique_id(GENERATOR_ID, "rated_power")]
        == devices[_unique_id(GENERATOR_ID, "status")]
    )
    assert (
        devices[_unique_id(GENERATOR_ID, "warranty_expiration")]
        == devices[_unique_id(GENERATOR_ID, "status")]
    )
    assert (
        devices[_unique_id(GENERATOR_ID, "missed_exercise")]
        == devices[_unique_id(GENERATOR_ID, "status")]
    )
    assert (
        devices[_unique_id(GENERATOR_ID, "reset_service_timer")]
        == devices[_unique_id(GENERATOR_ID, "status")]
    )
    assert (
        devices[_unique_id(GENERATOR_ID, "clear_maintenance_alert")]
        == devices[_unique_id(GENERATOR_ID, "status")]
    )
    assert (
        devices[_unique_id(GENERATOR_ID, "boost_polling")]
        == devices[_unique_id(GENERATOR_ID, "status")]
    )
    assert (
        devices[_unique_id(GENERATOR_ID, "error_code")]
        == devices[_unique_id(GENERATOR_ID, "status")]
    )
    assert (
        devices[_unique_id(PROPANE_ID, "device_battery_level")]
        == devices[_unique_id(PROPANE_ID, "status")]
    )
    assert (
        devices[_unique_id(PROPANE_ID, "remaining_fuel")]
        == devices[_unique_id(PROPANE_ID, "status")]
    )
    assert (
        devices[_unique_id(PROPANE_ID, "estimated_runtime")]
        == devices[_unique_id(PROPANE_ID, "status")]
    )


async def test_conditional_vpp_and_subscription_entities_register(hass: HomeAssistant):
    """VPP and subscription binary sensors register cleanly when API provides them."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id=ENTRY_ID,
        unique_id="user@example.com",
        data={
            CONF_USERNAME: "user@example.com",
            CONF_REFRESH_TOKEN: "rt",
            CONF_DPOP_PEM: DPoPKey.generate().to_pem_str(),
        },
    )
    entry.add_to_hass(hass)

    gen = _generator()
    gen.apparatusDetail.apparatusStatus = 5
    gen.apparatusDetail.eCodeLabel = "E1505"
    gen.apparatusDetail.enrolledInVpp = True
    gen.apparatusDetail.hasActiveVppEvent = True
    gen.apparatusDetail.subscription = Subscription(
        type=1, status=2, isLegacy=False, isDunning=True
    )
    gen.maintenanceSchedule = [
        MaintenanceScheduleItem(
            type="Inspect battery",
            date="2027-11-04T00:00:00Z",
            hours=None,
        ),
        MaintenanceScheduleItem(
            type="Perform Schedule A items.",
            date="2028-11-03T00:00:00Z",
            hours="199",
        ),
    ]

    with patch(
        "custom_components.generac.api.GeneracApiClient.async_get_data",
        return_value={GENERATOR_ID: gen},
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    registry = er.async_get(hass)
    by_unique_id = {
        e.unique_id: e for e in er.async_entries_for_config_entry(registry, ENTRY_ID)
    }
    assert _unique_id(GENERATOR_ID, "enrolled_in_vpp") in by_unique_id
    assert _unique_id(GENERATOR_ID, "active_vpp_event") in by_unique_id
    assert _unique_id(GENERATOR_ID, "subscription_dunning") in by_unique_id
    assert (
        hass.states.get(
            by_unique_id[_unique_id(GENERATOR_ID, "enrolled_in_vpp")].entity_id
        ).state
        == "on"
    )
    assert (
        hass.states.get(
            by_unique_id[_unique_id(GENERATOR_ID, "active_vpp_event")].entity_id
        ).state
        == "on"
    )
    assert (
        hass.states.get(
            by_unique_id[_unique_id(GENERATOR_ID, "subscription_dunning")].entity_id
        ).state
        == "on"
    )
    assert (
        hass.states.get(
            by_unique_id[_unique_id(GENERATOR_ID, "error_code")].entity_id
        ).state
        == "E1505"
    )
    maint_state = hass.states.get(
        by_unique_id[_unique_id(GENERATOR_ID, "next_maintenance_date")].entity_id
    )
    assert maint_state.state == "2027-11-04"
    assert maint_state.attributes["next_maintenance_type"] == "Battery Inspection"
    assert maint_state.attributes["schedule_a_date"] == "2028-11-03"
    assert maint_state.attributes["schedule_a_hours"] == 199


async def test_error_code_run_log_code_suppressed_in_registry(hass: HomeAssistant):
    """Run-log code 42 on a Ready generator registers error_code as unknown."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id=ENTRY_ID,
        unique_id="user@example.com",
        data={
            CONF_USERNAME: "user@example.com",
            CONF_REFRESH_TOKEN: "rt",
            CONF_DPOP_PEM: DPoPKey.generate().to_pem_str(),
        },
    )
    entry.add_to_hass(hass)

    gen = _generator()
    gen.apparatusDetail.apparatusStatus = 1
    gen.apparatusDetail.eCodeLabel = "42"

    with patch(
        "custom_components.generac.api.GeneracApiClient.async_get_data",
        return_value={GENERATOR_ID: gen},
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    registry = er.async_get(hass)
    by_unique_id = {
        e.unique_id: e for e in er.async_entries_for_config_entry(registry, ENTRY_ID)
    }
    error_code_entry = by_unique_id[_unique_id(GENERATOR_ID, "error_code")]
    assert error_code_entry.entity_id == "sensor.generator_error_code"
    assert hass.states.get(error_code_entry.entity_id).state == "unknown"


async def test_diesel_generator_fuel_level_coexists_with_propane_monitor(
    hass: HomeAssistant,
):
    """Diesel generator fuel_level (prop 74) coexists cleanly with propane fuel_level."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id=ENTRY_ID,
        unique_id="user@example.com",
        data={
            CONF_USERNAME: "user@example.com",
            CONF_REFRESH_TOKEN: "rt",
            CONF_DPOP_PEM: DPoPKey.generate().to_pem_str(),
        },
    )
    entry.add_to_hass(hass)

    gen = _generator()
    gen.apparatusDetail.properties.extend(
        [
            ApparatusDetail.Property(name="Fuel Level", value="73", type=74),
            ApparatusDetail.Property(name="Fuel Type", value="2", type=88),
        ]
    )
    gen.apparatusDetail.tuProperties = []

    with patch(
        "custom_components.generac.api.GeneracApiClient.async_get_data",
        return_value={GENERATOR_ID: gen, PROPANE_ID: _propane()},
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(registry, ENTRY_ID)
    by_unique_id = {e.unique_id: e for e in entries}
    assert not [e.entity_id for e in entries if e.entity_id.endswith("_2")]

    gen_fuel = by_unique_id[_unique_id(GENERATOR_ID, "fuel_level")]
    propane_fuel = by_unique_id[_unique_id(PROPANE_ID, "fuel_level")]
    assert gen_fuel.entity_id == "sensor.generator_fuel_level"
    assert propane_fuel.entity_id == "sensor.propane_tank_fuel_level"
    assert (
        gen_fuel.device_id == by_unique_id[_unique_id(GENERATOR_ID, "status")].device_id
    )
    assert (
        propane_fuel.device_id
        == by_unique_id[_unique_id(PROPANE_ID, "status")].device_id
    )
    assert gen_fuel.device_id != propane_fuel.device_id

    gen_fuel_state = hass.states.get(gen_fuel.entity_id)
    assert gen_fuel_state.state == "73.0"
    assert gen_fuel_state.attributes["unit_of_measurement"] == "%"
    assert gen_fuel_state.attributes["icon"] == "mdi:fuel"

    propane_fuel_state = hass.states.get(propane_fuel.entity_id)
    assert propane_fuel_state.state == "45.0"
    assert propane_fuel_state.attributes["unit_of_measurement"] == "%"
    assert propane_fuel_state.attributes["icon"] == "mdi:propane-tank"

    gen_fuel_type = by_unique_id[_unique_id(GENERATOR_ID, "fuel_type")]
    propane_fuel_type = by_unique_id[_unique_id(PROPANE_ID, "fuel_type")]
    assert gen_fuel_type.entity_id == "sensor.generator_fuel_type"
    assert propane_fuel_type.entity_id == "sensor.propane_tank_fuel_type"
    assert hass.states.get(gen_fuel_type.entity_id).state == "diesel"
    assert hass.states.get(propane_fuel_type.entity_id).state == "propane"

    for propane_only in (
        "capacity",
        "remaining_fuel",
        "estimated_runtime",
        "orientation",
    ):
        assert _unique_id(GENERATOR_ID, propane_only) not in by_unique_id


async def test_additional_generator_detail_sensors_register(hass: HomeAssistant):
    """Conditional detail property sensors register on the generator device."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id=ENTRY_ID,
        unique_id="user@example.com",
        data={
            CONF_USERNAME: "user@example.com",
            CONF_REFRESH_TOKEN: "rt",
            CONF_DPOP_PEM: DPoPKey.generate().to_pem_str(),
        },
    )
    entry.add_to_hass(hass)

    gen = _generator()
    gen.apparatusDetail.properties.extend(
        [
            ApparatusDetail.Property(name="Fuel Type", value="1", type=88),
            ApparatusDetail.Property(name="Oil Level", value="2", type=130),
            ApparatusDetail.Property(
                name="WIFI STATION SSID/Name", value="HomeNet", type=136
            ),
            ApparatusDetail.Property(
                name="G3 Firmware Version", value="1.4.2", type=137
            ),
            ApparatusDetail.Property(
                name="Wifi Station Status", value="Connected", type=138
            ),
        ]
    )

    with patch(
        "custom_components.generac.api.GeneracApiClient.async_get_data",
        return_value={GENERATOR_ID: gen},
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    registry = er.async_get(hass)
    by_unique_id = {
        e.unique_id: e for e in er.async_entries_for_config_entry(registry, ENTRY_ID)
    }
    gen_device_id = by_unique_id[_unique_id(GENERATOR_ID, "status")].device_id
    expected = {
        "fuel_type": (
            "sensor.generator_fuel_type",
            "natural_gas",
            "Generator Fuel Type",
        ),
        "oil_level": ("sensor.generator_oil_level", "good", "Generator Oil Level"),
        "wifi_name": (
            "sensor.generator_wi_fi_name",
            "HomeNet",
            "Generator Wi-Fi Name",
        ),
        "g3_firmware_version": (
            "sensor.generator_g3_firmware_version",
            "1.4.2",
            "Generator G3 Firmware Version",
        ),
        "wifi_station_status": (
            "sensor.generator_wi_fi_station_status",
            "Connected",
            "Generator Wi-Fi Station Status",
        ),
    }
    for key, (entity_id, state_val, friendly_name) in expected.items():
        reg_entry = by_unique_id[_unique_id(GENERATOR_ID, key)]
        assert reg_entry.entity_id == entity_id
        assert reg_entry.device_id == gen_device_id
        assert reg_entry.translation_key == key
        state = hass.states.get(entity_id)
        assert state.state == state_val
        assert state.attributes["friendly_name"] == friendly_name


async def test_specifications_mac_populates_device_registry_connections(
    hass: HomeAssistant,
):
    """Valid MAC address in specifications is attached to the HA device registry entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id=ENTRY_ID,
        unique_id="user@example.com",
        data={
            CONF_USERNAME: "user@example.com",
            CONF_REFRESH_TOKEN: "rt",
            CONF_DPOP_PEM: DPoPKey.generate().to_pem_str(),
        },
    )
    entry.add_to_hass(hass)

    gen = _generator()
    gen.specifications = ApparatusInfo(
        productType="Air-Cooled",
        description="16KW GUARDIAN-NO T/SW AL",
        properties=[
            ApparatusProperty(name="MAC Address", value="AA:BB:CC:DD:EE:FF"),
        ],
        attributes=[
            ApparatusAttribute(name="Rated Output", value="16 kW", type=1),
        ],
    )
    gen.warranty = ApparatusWarranty(
        description="5 Year Limited",
        startDate="2021-02-26T00:00:00",
        expirationDate="2026-02-25T00:00:00",
        duration="5 Years",
    )

    with patch(
        "custom_components.generac.api.GeneracApiClient.async_get_data",
        return_value={GENERATOR_ID: gen},
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    dev_reg = dr.async_get(hass)
    devices = dr.async_entries_for_config_entry(dev_reg, ENTRY_ID)
    assert len(devices) == 1
    assert devices[0].connections == {(dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:dd:ee:ff")}


async def test_specifications_mac_updates_device_registry_on_later_poll(
    hass: HomeAssistant,
):
    """If specifications fails at startup and arrives on a later poll, device connections update."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id=ENTRY_ID,
        unique_id="user@example.com",
        data={
            CONF_USERNAME: "user@example.com",
            CONF_REFRESH_TOKEN: "rt",
            CONF_DPOP_PEM: DPoPKey.generate().to_pem_str(),
        },
    )
    entry.add_to_hass(hass)

    gen_initial = _generator()
    gen_later = _generator()
    gen_later.specifications = ApparatusInfo(
        properties=[ApparatusProperty(name="MAC Address", value="AA:BB:CC:DD:EE:FF")]
    )

    with patch(
        "custom_components.generac.api.GeneracApiClient.async_get_data",
        side_effect=[{GENERATOR_ID: gen_initial}, {GENERATOR_ID: gen_later}],
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        dev_reg = dr.async_get(hass)
        devices = dr.async_entries_for_config_entry(dev_reg, ENTRY_ID)
        assert len(devices) == 1
        assert devices[0].connections == set()

        coordinator = hass.data[DOMAIN][entry.entry_id]
        await coordinator.async_refresh()
        await hass.async_block_till_done()

        devices = dr.async_entries_for_config_entry(dev_reg, ENTRY_ID)
        assert len(devices) == 1
        assert devices[0].connections == {
            (dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:dd:ee:ff")
        }


async def test_specifications_mac_collision_does_not_fail_poll(
    hass: HomeAssistant, caplog
):
    """If another device in the entry already owns the MAC, warn once and stay online."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id=ENTRY_ID,
        unique_id="user@example.com",
        data={
            CONF_USERNAME: "user@example.com",
            CONF_REFRESH_TOKEN: "rt",
            CONF_DPOP_PEM: DPoPKey.generate().to_pem_str(),
        },
    )
    entry.add_to_hass(hass)

    dev_reg = dr.async_get(hass)
    dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "other-device")},
        connections={(dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:dd:ee:ff")},
        name="Other Generator",
    )

    gen_initial = _generator()
    gen_later = _generator()
    gen_later.specifications = ApparatusInfo(
        properties=[ApparatusProperty(name="MAC Address", value="AA:BB:CC:DD:EE:FF")]
    )

    with patch(
        "custom_components.generac.api.GeneracApiClient.async_get_data",
        side_effect=[
            {GENERATOR_ID: gen_initial},
            {GENERATOR_ID: gen_later},
            {GENERATOR_ID: gen_later},
        ],
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        coordinator = hass.data[DOMAIN][entry.entry_id]
        caplog.clear()
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        await coordinator.async_refresh()
        await hass.async_block_till_done()

        assert coordinator.last_update_success is True
        assert coordinator.is_online is True
        collision_warnings = [
            rec
            for rec in caplog.records
            if "Skipping MAC connection update" in rec.message
        ]
        assert len(collision_warnings) == 1
        gen_device = next(
            d
            for d in dr.async_entries_for_config_entry(dev_reg, ENTRY_ID)
            if (DOMAIN, GENERATOR_ID) in d.identifiers
        )
        assert gen_device.connections == set()


def test_every_entity_class_declares_its_own_stable_key():
    """No entity class may inherit or infer its unique_id suffix."""
    from custom_components.generac import binary_sensor
    from custom_components.generac import button
    from custom_components.generac import image
    from custom_components.generac import sensor
    from custom_components.generac import weather
    from custom_components.generac.entity import GeneracEntity

    classes = [
        obj
        for module in (binary_sensor, button, image, sensor, weather)
        for obj in vars(module).values()
        if isinstance(obj, type)
        and issubclass(obj, GeneracEntity)
        and obj is not GeneracEntity
    ]
    assert len(classes) == 54
    keys = {}
    for cls in classes:
        assert "entity_key" in vars(cls), cls.__name__
        keys.setdefault(cls.entity_key, []).append(cls.__name__)
    # Keys only need to be unique per platform; none collide even globally.
    assert all(len(names) == 1 for names in keys.values()), keys
    historical = {
        suffix
        for platforms in HISTORICAL_SUFFIXES.values()
        for suffixes in platforms.values()
        for suffix in suffixes
    }
    assert historical <= set(keys)

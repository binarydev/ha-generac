"""Test the Generac diagnostics."""
from unittest.mock import MagicMock

from custom_components.generac.diagnostics import async_get_config_entry_diagnostics
from custom_components.generac.models import Apparatus
from custom_components.generac.models import ApparatusAttribute
from custom_components.generac.models import ApparatusDetail
from custom_components.generac.models import ApparatusInfo
from custom_components.generac.models import ApparatusProperty
from custom_components.generac.models import ApparatusWarranty
from custom_components.generac.models import ExerciseSchedule
from custom_components.generac.models import Item


async def test_diagnostics(hass):
    """Test the diagnostics."""
    coordinator = MagicMock()
    coordinator.data = {
        "12345": Item(
            apparatus=Apparatus(
                serialNumber="1234567890",
                apparatusId=12345,
                localizedAddress="123 Main St",
            ),
            apparatusDetail=ApparatusDetail(
                deviceSsid="TestSSID",
            ),
        )
    }
    entry = MagicMock()
    entry.entry_id = "test_entry_id"
    hass.data = {"generac": {"test_entry_id": coordinator}}

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    assert diagnostics["data"]["device_0"]["apparatus"]["serialNumber"] == "REDACTED"
    assert diagnostics["data"]["device_0"]["apparatus"]["apparatusId"] == "REDACTED"
    assert (
        diagnostics["data"]["device_0"]["apparatus"]["localizedAddress"] == "REDACTED"
    )
    assert (
        diagnostics["data"]["device_0"]["apparatusDetail"]["deviceSsid"] == "REDACTED"
    )


async def test_diagnostics_redacts_identifiers_emails_and_ips(hass):
    """Device IDs never leak via dict keys; emails and IPs get correct labels."""
    coordinator = MagicMock()
    coordinator.data = {
        "98765": Item(
            apparatus=Apparatus(
                apparatusId=98765,
                panelId="PANEL-1",
                preferredDealerEmail="dealer@example.com",
                preferredDealerName="Dealer <dealer@example.com>",
                properties=[
                    Apparatus.Property(name="ip", value="192.0.2.10", type=1),
                    Apparatus.Property(name="ip6", value="2001:db8::1", type=2),
                ],
            ),
            apparatusDetail=ApparatusDetail(shortDeviceId="SHORT-1"),
        )
    }
    entry = MagicMock()
    entry.entry_id = "test_entry_id"
    hass.data = {"generac": {"test_entry_id": coordinator}}

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    assert diagnostics["status"] == "loaded"
    assert list(diagnostics["data"]) == ["device_0"]
    assert "98765" not in str(diagnostics)
    apparatus = diagnostics["data"]["device_0"]["apparatus"]
    assert apparatus["panelId"] == "REDACTED"
    assert apparatus["preferredDealerEmail"] == "REDACTED_EMAIL"
    assert apparatus["preferredDealerName"] == "REDACTED_EMAIL"
    assert apparatus["properties"][0]["value"] == "REDACTED_IPV4"
    assert apparatus["properties"][1]["value"] == "REDACTED_IPV6"
    assert diagnostics["data"]["device_0"]["apparatusDetail"]["shortDeviceId"] == (
        "REDACTED"
    )
    for secret in ("PANEL-1", "SHORT-1", "dealer@example.com", "192.0.2.10"):
        assert secret not in str(diagnostics)


async def test_diagnostics_before_entry_is_loaded(hass):
    """Diagnostics for an entry that never loaded don't raise KeyError."""
    entry = MagicMock()
    entry.entry_id = "missing"
    hass.data = {}
    assert await async_get_config_entry_diagnostics(hass, entry) == {
        "status": "not_loaded",
        "data": {},
    }


async def test_diagnostics_preserves_raw_ecode_label(hass):
    """Raw eCodeLabel values (such as run-log code '42') stay unredacted for debugging."""
    coordinator = MagicMock()
    coordinator.data = {
        "12345": Item(
            apparatus=Apparatus(
                apparatusId=12345,
                serialNumber="SN-RAW-ECODE",
            ),
            apparatusDetail=ApparatusDetail(
                apparatusStatus=1,
                eCodeLabel="42",
                showWarning=False,
            ),
        )
    }
    entry = MagicMock()
    entry.entry_id = "test_entry_id"
    hass.data = {"generac": {"test_entry_id": coordinator}}

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    assert diagnostics["data"]["device_0"]["apparatus"]["serialNumber"] == "REDACTED"
    assert diagnostics["data"]["device_0"]["apparatusDetail"]["eCodeLabel"] == "42"


async def test_diagnostics_preserves_generator_fuel_properties(hass):
    """Generator fuel properties (types 74 and 88) stay unredacted while PII is redacted."""
    coordinator = MagicMock()
    coordinator.data = {
        "12345": Item(
            apparatus=Apparatus(
                apparatusId=12345,
                serialNumber="SN-DIESEL-1",
            ),
            apparatusDetail=ApparatusDetail(
                apparatusId=12345,
                properties=[
                    ApparatusDetail.Property(name="Fuel Level", value="73", type=74),
                    ApparatusDetail.Property(name="Fuel Type", value="2", type=88),
                ],
                tuProperties=[],
            ),
        )
    }
    entry = MagicMock()
    entry.entry_id = "test_entry_id"
    hass.data = {"generac": {"test_entry_id": coordinator}}

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    device = diagnostics["data"]["device_0"]
    assert device["apparatus"]["apparatusId"] == "REDACTED"
    assert device["apparatus"]["serialNumber"] == "REDACTED"
    assert device["apparatusDetail"]["apparatusId"] == "REDACTED"
    assert device["apparatusDetail"]["properties"] == [
        {"name": "Fuel Level", "value": "73", "type": 74},
        {"name": "Fuel Type", "value": "2", "type": 88},
    ]
    assert "SN-DIESEL-1" not in str(diagnostics)
    assert "12345" not in str(diagnostics)


async def test_diagnostics_redacts_wifi_name_property_and_preserves_others(hass):
    """WiFiName detail property (type 136) value is redacted; other properties stay visible."""
    coordinator = MagicMock()
    coordinator.data = {
        "12345": Item(
            apparatus=Apparatus(apparatusId=12345, serialNumber="SN-WIFI-1"),
            apparatusDetail=ApparatusDetail(
                apparatusId=12345,
                properties=[
                    ApparatusDetail.Property(
                        name="WIFI STATION SSID/Name",
                        value="SecretHomeWiFi",
                        type=136,
                    ),
                    ApparatusDetail.Property(
                        name="WIFI STATION SSID/Name",
                        value="SecretHomeWiFiStr",
                        type=" 136 ",
                    ),
                    ApparatusDetail.Property(
                        name="Bool Type Prop",
                        value="KeepMe",
                        type=True,
                    ),
                    ApparatusDetail.Property(
                        name="None Type Prop",
                        value="KeepMeToo",
                        type=None,
                    ),
                    ApparatusDetail.Property(
                        name="G3 Firmware Version", value="1.4.2", type=137
                    ),
                    ApparatusDetail.Property(
                        name="Wifi Station Status", value="Connected", type=138
                    ),
                    ApparatusDetail.Property(name="Oil Level", value="OK", type=130),
                ],
            ),
        )
    }
    entry = MagicMock()
    entry.entry_id = "test_entry_id"
    hass.data = {"generac": {"test_entry_id": coordinator}}

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    props = diagnostics["data"]["device_0"]["apparatusDetail"]["properties"]
    assert props == [
        {"name": "WIFI STATION SSID/Name", "value": "REDACTED", "type": 136},
        {"name": "WIFI STATION SSID/Name", "value": "REDACTED", "type": " 136 "},
        {"name": "Bool Type Prop", "value": "KeepMe", "type": True},
        {"name": "None Type Prop", "value": "KeepMeToo", "type": None},
        {"name": "G3 Firmware Version", "value": "1.4.2", "type": 137},
        {"name": "Wifi Station Status", "value": "Connected", "type": 138},
        {"name": "Oil Level", "value": "OK", "type": 130},
    ]
    assert "SecretHomeWiFi" not in str(diagnostics)
    assert "SecretHomeWiFiStr" not in str(diagnostics)


async def test_diagnostics_redacts_specifications_mac_and_serial_preserves_warranty(
    hass,
):
    """MAC addresses and serial numbers in specifications are redacted; rated output and warranty stay visible."""
    coordinator = MagicMock()
    coordinator.data = {
        "12345": Item(
            apparatus=Apparatus(apparatusId=12345, serialNumber="SN-123"),
            apparatusDetail=ApparatusDetail(apparatusId=12345),
            specifications=ApparatusInfo(
                apparatusId=12345,
                productType="Air-Cooled",
                description="16KW GUARDIAN-NO T/SW AL",
                properties=[
                    ApparatusProperty(
                        name="MAC Address", value="AA:BB:CC:DD:EE:FF", type="Device"
                    ),
                    ApparatusProperty(
                        name="mac_address", value="112233445566", type="Device"
                    ),
                    ApparatusProperty(
                        name="wifi_mac", value="665544332211", type="Device"
                    ),
                    ApparatusProperty(
                        name="Wi-Fi BSSID", value="aabbccddeeff", type="Device"
                    ),
                    ApparatusProperty(
                        name="serial_number", value="3009876543", type="General"
                    ),
                    ApparatusProperty(
                        name="serialNumber", value="3009876544", type="General"
                    ),
                    ApparatusProperty(
                        name="deviceSsid", value="MyGenSSID", type="Device"
                    ),
                    ApparatusProperty(
                        name="IMEI", value="356938035643809", type="Device"
                    ),
                    ApparatusProperty(
                        name="Model Number", value="G0070360", type="General"
                    ),
                ],
                attributes=[
                    ApparatusAttribute(name="Rated Output", value="16 kW", type=1)
                ],
            ),
            warranty=ApparatusWarranty(
                number="11",
                description="5 Year Limited",
                startDate="2021-02-26T00:00:00",
                expirationDate="2026-02-25T00:00:00",
                duration="5 Years",
            ),
        )
    }
    entry = MagicMock()
    entry.entry_id = "test_entry_id"
    hass.data = {"generac": {"test_entry_id": coordinator}}

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    specs = diagnostics["data"]["device_0"]["specifications"]
    assert specs["apparatusId"] == "REDACTED"
    assert specs["productType"] == "Air-Cooled"
    assert specs["description"] == "16KW GUARDIAN-NO T/SW AL"
    assert specs["properties"] == [
        {"name": "MAC Address", "value": "REDACTED_MAC", "type": "Device"},
        {"name": "mac_address", "value": "REDACTED", "type": "Device"},
        {"name": "wifi_mac", "value": "REDACTED", "type": "Device"},
        {"name": "Wi-Fi BSSID", "value": "REDACTED", "type": "Device"},
        {"name": "serial_number", "value": "REDACTED", "type": "General"},
        {"name": "serialNumber", "value": "REDACTED", "type": "General"},
        {"name": "deviceSsid", "value": "REDACTED", "type": "Device"},
        {"name": "IMEI", "value": "REDACTED", "type": "Device"},
        {"name": "Model Number", "value": "G0070360", "type": "General"},
    ]
    assert specs["attributes"] == [
        {"name": "Rated Output", "value": "16 kW", "type": 1}
    ]
    warranty = diagnostics["data"]["device_0"]["warranty"]
    assert warranty["expirationDate"] == "2026-02-25T00:00:00"
    assert warranty["duration"] == "5 Years"
    for secret in (
        "AA:BB:CC:DD:EE:FF",
        "112233445566",
        "665544332211",
        "aabbccddeeff",
        "3009876543",
        "3009876544",
        "MyGenSSID",
        "356938035643809",
        "SN-123",
    ):
        assert secret not in str(diagnostics)


async def test_diagnostics_redacts_exercise_schedule_ids_and_preserves_schedule(hass):
    """Exercise schedule redacts apparatusId/apparatusPanelId while keeping schedule fields."""
    coordinator = MagicMock()
    coordinator.data = {
        "12345": Item(
            apparatus=Apparatus(apparatusId=12345, serialNumber="SN-123"),
            apparatusDetail=ApparatusDetail(apparatusId=12345),
            exerciseSchedule=ExerciseSchedule(
                apparatusId=12345,
                apparatusName="Generator",
                apparatusPanelId="PANEL-21-SECRET",
                scheduleIsSet=True,
                interval=0,
                day=1,
                timeUtc="11:00:00",
                smartExerciseEnabled=True,
                transferInterval=1,
            ),
        )
    }
    entry = MagicMock()
    entry.entry_id = "test_entry_id"
    hass.data = {"generac": {"test_entry_id": coordinator}}

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    schedule = diagnostics["data"]["device_0"]["exerciseSchedule"]
    assert schedule["apparatusId"] == "REDACTED"
    assert schedule["apparatusPanelId"] == "REDACTED"
    assert schedule["scheduleIsSet"] is True
    assert schedule["interval"] == 0
    assert schedule["day"] == 1
    assert schedule["timeUtc"] == "11:00:00"
    assert schedule["smartExerciseEnabled"] is True
    assert schedule["transferInterval"] == 1
    assert "PANEL-21-SECRET" not in str(diagnostics)
    assert "12345" not in str(diagnostics)

"""Test the Generac entity."""
from unittest.mock import MagicMock

from custom_components.generac.entity import GeneracEntity
from custom_components.generac.models import Apparatus
from custom_components.generac.models import ApparatusDetail
from custom_components.generac.models import ApparatusInfo
from custom_components.generac.models import ApparatusProperty
from custom_components.generac.models import Item
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC


def get_mock_item() -> Item:
    """Return a mock Item object."""
    return Item(
        apparatus=Apparatus(
            name="Test Generator",
            modelNumber="G12345",
        ),
        apparatusDetail=ApparatusDetail(),
    )


async def test_entity(hass):
    """Test the entity."""
    coordinator = MagicMock()
    entry = MagicMock()
    entry.entry_id = "test_entry_id"
    item = get_mock_item()
    entity = GeneracEntity(coordinator, entry, "12345", item)
    entity.hass = hass
    entity.async_write_ha_state = MagicMock()

    assert entity.device_info == {
        "identifiers": {("generac", "12345")},
        "name": "Test Generator",
        "model": "G12345",
        "manufacturer": "Generac",
    }
    assert entity.extra_state_attributes == {
        "attribution": "Data provided by https://app.mobilelinkgen.com/api. This is reversed engineered. Heavily inspired by https://github.com/digitaldan/openhab-addons/blob/generac-2.0/bundles/org.openhab.binding.generacmobilelink/README.md",
        "id": "12345",
        "integration": "generac",
    }
    assert entity.available is True

    # Test coordinator update
    new_item = Item(
        apparatus=Apparatus(
            name="New Test Generator",
            modelNumber="G67890",
        ),
        apparatusDetail=ApparatusDetail(),
    )
    coordinator.data = {"12345": new_item}
    entity._handle_coordinator_update()
    assert entity.item == new_item
    assert entity.async_write_ha_state.called


async def test_entity_missing_device_falls_back_to_empty_item(hass):
    """If a device disappears from coordinator.data the entity stays alive but unavailable."""
    from custom_components.generac.entity import _EMPTY_ITEM

    coordinator = MagicMock()
    coordinator.is_online = True
    entry = MagicMock()
    entry.entry_id = "test_entry_id"

    item = get_mock_item()
    entity = GeneracEntity(coordinator, entry, "12345", item)
    entity.hass = hass
    entity.async_write_ha_state = MagicMock()

    # Simulate a coordinator refresh where this device is no longer reported.
    coordinator.data = {}
    entity._handle_coordinator_update()

    assert entity.item is _EMPTY_ITEM
    assert entity.available is False
    assert entity.async_write_ha_state.called


async def test_entity_unavailable_after_failed_poll(hass):
    """A failed coordinator refresh marks entities unavailable."""
    coordinator = MagicMock()
    coordinator.is_online = True
    coordinator.last_update_success = False
    entry = MagicMock()
    entity = GeneracEntity(coordinator, entry, "12345", get_mock_item())
    assert entity.available is False


async def test_entity_update_tolerates_missing_coordinator_data(hass):
    """coordinator.data of None leaves the entity alive but unavailable."""
    from custom_components.generac.entity import _EMPTY_ITEM

    coordinator = MagicMock()
    coordinator.data = None
    entity = GeneracEntity(coordinator, MagicMock(), "12345", get_mock_item())
    entity.hass = hass
    entity.async_write_ha_state = MagicMock()
    entity._handle_coordinator_update()
    assert entity.item is _EMPTY_ITEM
    assert entity.available is False


async def test_entity_device_info_includes_validated_mac_connection():
    """Valid non-zero MAC addresses from specifications populate DeviceInfo.connections."""
    item = get_mock_item()
    item.specifications = ApparatusInfo(
        properties=[
            ApparatusProperty(name="MAC Address", value="AA-BB-CC-DD-EE-FF"),
        ]
    )
    entity = GeneracEntity(MagicMock(), MagicMock(), "12345", item)
    assert entity.device_info["connections"] == {
        (CONNECTION_NETWORK_MAC, "aa:bb:cc:dd:ee:ff")
    }


async def test_entity_device_info_skips_placeholder_mac_connection():
    """All-zero or invalid MAC addresses are omitted from DeviceInfo.connections."""
    for bad_mac in ("00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF", "not-a-mac"):
        item = get_mock_item()
        item.specifications = ApparatusInfo(
            properties=[ApparatusProperty(name="MAC Address", value=bad_mac)]
        )
        entity = GeneracEntity(MagicMock(), MagicMock(), "12345", item)
        assert "connections" not in entity.device_info

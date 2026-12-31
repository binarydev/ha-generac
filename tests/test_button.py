"""Tests for the Generac button platform, service reset flow, and boost trigger."""
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
from unittest.mock import patch

import aiohttp
import pytest
from custom_components.generac import button as button_platform
from custom_components.generac.api import InvalidCredentialsException
from custom_components.generac.api import SessionExpiredException
from custom_components.generac.auth import DPoPKey
from custom_components.generac.button import buttons
from custom_components.generac.button import ClearMaintenanceAlertButton
from custom_components.generac.button import OutageBoostButton
from custom_components.generac.button import ResetServiceTimerButton
from custom_components.generac.const import CONF_DPOP_PEM
from custom_components.generac.const import CONF_REFRESH_TOKEN
from custom_components.generac.const import CONF_SERVICE_INTERVAL_HOURS
from custom_components.generac.const import CONF_USERNAME
from custom_components.generac.const import DEVICE_TYPE_GENERATOR
from custom_components.generac.const import DEVICE_TYPE_PROPANE_MONITOR
from custom_components.generac.const import DOMAIN
from custom_components.generac.coordinator import GeneracDataUpdateCoordinator
from custom_components.generac.models import Apparatus
from custom_components.generac.models import ApparatusDetail
from custom_components.generac.models import Item
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry


def _make_item(device_type: int, run_time: float = 100.0) -> Item:
    return Item(
        apparatus=Apparatus(
            apparatusId=12345,
            name="Generator",
            type=device_type,
        ),
        apparatusDetail=ApparatusDetail(
            apparatusId=12345,
            name="Generator",
            apparatusStatus=1,
            properties=[
                ApparatusDetail.Property(name="Run Hours", value=run_time, type=71),
                ApparatusDetail.Property(name="Battery Voltage", value=13.4, type=70),
            ],
        ),
    )


def test_button_selection() -> None:
    """Button entities are registered only for generators."""
    gen = _make_item(DEVICE_TYPE_GENERATOR)
    propane = _make_item(DEVICE_TYPE_PROPANE_MONITOR)
    assert buttons(gen) == [
        ResetServiceTimerButton,
        ClearMaintenanceAlertButton,
        OutageBoostButton,
    ]
    assert buttons(propane) == []


async def test_reset_service_timer_button_unit() -> None:
    """Unit test ResetServiceTimerButton properties and async_press delegation."""
    coordinator = MagicMock()
    coordinator.async_reset_service_timer = AsyncMock()
    entry = MagicMock()
    entry.entry_id = "entry1"
    btn = ResetServiceTimerButton(
        coordinator, entry, "12345", _make_item(DEVICE_TYPE_GENERATOR)
    )

    assert btn.entity_key == "reset_service_timer"
    assert btn.translation_key == "reset_service_timer"
    assert btn.icon == "mdi:wrench-check"
    assert btn.unique_id == "entry1_12345_generac_12345_reset_service_timer"

    await btn.async_press()
    coordinator.async_reset_service_timer.assert_awaited_once_with("12345")


async def test_outage_boost_button_metadata_and_press(hass: HomeAssistant) -> None:
    """OutageBoostButton exposes expected attributes and triggers boost on press."""
    coordinator = MagicMock()
    coordinator.async_trigger_boost = AsyncMock()
    entry = MagicMock()
    entry.entry_id = "entry1"
    item = _make_item(DEVICE_TYPE_GENERATOR)

    btn = OutageBoostButton(coordinator, entry, "12345", item)
    assert btn.entity_key == "boost_polling"
    assert btn.translation_key == "boost_polling"
    assert btn.icon == "mdi:lightning-bolt-circle"
    assert btn.unique_id == "entry1_12345_generac_12345_boost_polling"

    await btn.async_press()
    coordinator.async_trigger_boost.assert_awaited_once_with()


async def test_button_setup_creates_only_generator_entities(
    hass: HomeAssistant,
) -> None:
    """Button setup creates generator buttons only for generators."""
    coordinator = MagicMock()
    coordinator.data = {
        "gen1": _make_item(DEVICE_TYPE_GENERATOR),
        "tank1": _make_item(DEVICE_TYPE_PROPANE_MONITOR),
    }
    entry = MagicMock()
    entry.entry_id = "entry1"
    hass.data[DOMAIN] = {"entry1": coordinator}

    added: list = []
    await button_platform.async_setup_entry(hass, entry, added.extend)
    assert [type(b) for b in added] == [
        ResetServiceTimerButton,
        ClearMaintenanceAlertButton,
        OutageBoostButton,
    ]
    assert all(b.device_id == "gen1" for b in added)

    coordinator.data = None
    added_empty: list = []
    await button_platform.async_setup_entry(hass, entry, added_empty.extend)
    assert added_empty == []


async def test_reset_service_timer_button_end_to_end(hass: HomeAssistant) -> None:
    """Pressing the button resets hours_until_service, clears Repairs issue, and persists without reloading."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="btn_entry",
        unique_id="user@example.com",
        data={
            CONF_USERNAME: "user@example.com",
            CONF_REFRESH_TOKEN: "rt",
            CONF_DPOP_PEM: DPoPKey.generate().to_pem_str(),
        },
        options={CONF_SERVICE_INTERVAL_HOURS: 100},
    )
    entry.add_to_hass(hass)

    initial_data = {"12345": _make_item(DEVICE_TYPE_GENERATOR, run_time=50.0)}
    overdue_data = {"12345": _make_item(DEVICE_TYPE_GENERATOR, run_time=155.0)}
    post_reset_data = {"12345": _make_item(DEVICE_TYPE_GENERATOR, run_time=155.0)}
    mock_get_data = AsyncMock(side_effect=[initial_data, overdue_data, post_reset_data])

    with (
        patch(
            "custom_components.generac.api.GeneracApiClient.async_get_data",
            mock_get_data,
        ),
        patch(
            "custom_components.generac.api.GeneracApiClient.invalidate_maintenance_details"
        ) as mock_invalidate,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert hass.states.get("sensor.generator_hours_until_service").state == "100.0"
        assert (
            ir.async_get(hass).async_get_issue(
                DOMAIN, f"maintenance_due_{entry.entry_id}_12345"
            )
            is None
        )

        # Advance runtime past 100h service interval
        coordinator = hass.data[DOMAIN][entry.entry_id]
        await coordinator.async_refresh()
        await hass.async_block_till_done()

        assert hass.states.get("sensor.generator_hours_until_service").state == "0.0"
        assert (
            ir.async_get(hass).async_get_issue(
                DOMAIN, f"maintenance_due_{entry.entry_id}_12345"
            )
            is not None
        )

        # Press the Reset Maintenance Timer button; entry.data must stay untouched & no reload
        original_data = dict(entry.data)
        with patch.object(
            hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
        ) as mock_reload:
            await hass.services.async_call(
                "button",
                "press",
                {"entity_id": "button.generator_reset_maintenance_timer"},
                blocking=True,
            )
            await hass.async_block_till_done()
            mock_reload.assert_not_called()

        assert dict(entry.data) == original_data
        assert hass.states.get("sensor.generator_hours_until_service").state == "100.0"
        assert (
            ir.async_get(hass).async_get_issue(
                DOMAIN, f"maintenance_due_{entry.entry_id}_12345"
            )
            is None
        )
        assert (
            coordinator.readiness.get_device_state("12345")["service_baseline_hours"]
            == 155.0
        )
        mock_invalidate.assert_called_once_with("12345")
        assert mock_get_data.await_count == 3


async def test_button_press_service_triggers_boost(hass: HomeAssistant) -> None:
    """Pressing the registered Outage Boost Poll entity via HA invokes async_trigger_boost."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="entry1",
        data={
            CONF_USERNAME: "user@example.com",
            CONF_REFRESH_TOKEN: "rt",
            CONF_DPOP_PEM: DPoPKey.generate().to_pem_str(),
        },
    )
    entry.add_to_hass(hass)

    data = {"12345": _make_item(DEVICE_TYPE_GENERATOR)}
    with patch(
        "custom_components.generac.api.GeneracApiClient.async_get_data",
        return_value=data,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    with patch.object(
        GeneracDataUpdateCoordinator,
        "async_trigger_boost",
        new_callable=AsyncMock,
    ) as mock_boost:
        await hass.services.async_call(
            "button",
            "press",
            {"entity_id": "button.generator_outage_boost_poll"},
            blocking=True,
        )

    mock_boost.assert_awaited_once_with()


async def test_clear_maintenance_alert_button_unit() -> None:
    """Unit test ClearMaintenanceAlertButton properties and async_press delegation."""
    coordinator = MagicMock()
    coordinator.async_clear_maintenance_alert = AsyncMock()
    entry = MagicMock()
    entry.entry_id = "entry1"
    btn = ClearMaintenanceAlertButton(
        coordinator, entry, "12345", _make_item(DEVICE_TYPE_GENERATOR)
    )

    assert btn.entity_key == "clear_maintenance_alert"
    assert btn.translation_key == "clear_maintenance_alert"
    assert btn.icon == "mdi:bell-check-outline"
    assert btn.unique_id == "entry1_12345_generac_12345_clear_maintenance_alert"

    await btn.async_press()
    coordinator.async_clear_maintenance_alert.assert_awaited_once_with("12345")


async def test_clear_maintenance_alert_button_end_to_end(hass: HomeAssistant) -> None:
    """Pressing Clear Maintenance Alert calls the cloud endpoint, invalidates cache, and refreshes."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="clear_entry",
        unique_id="user@example.com",
        data={
            CONF_USERNAME: "user@example.com",
            CONF_REFRESH_TOKEN: "rt",
            CONF_DPOP_PEM: DPoPKey.generate().to_pem_str(),
        },
        options={CONF_SERVICE_INTERVAL_HOURS: 0},
    )
    entry.add_to_hass(hass)

    alert_item = _make_item(DEVICE_TYPE_GENERATOR)
    alert_item.apparatusDetail.hasMaintenanceAlert = True
    cleared_item = _make_item(DEVICE_TYPE_GENERATOR)
    cleared_item.apparatusDetail.hasMaintenanceAlert = False

    with (
        patch(
            "custom_components.generac.api.GeneracApiClient.async_get_data",
            AsyncMock(side_effect=[{"12345": alert_item}, {"12345": cleared_item}]),
        ),
        patch(
            "custom_components.generac.api.GeneracApiClient.clear_maintenance_alert",
            AsyncMock(),
        ) as mock_clear,
        patch(
            "custom_components.generac.api.GeneracApiClient.invalidate_maintenance_details"
        ) as mock_invalidate,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert (
            hass.states.get("binary_sensor.generator_maintenance_alert").state == "on"
        )
        assert (
            ir.async_get(hass).async_get_issue(
                DOMAIN, f"maintenance_due_{entry.entry_id}_12345"
            )
            is not None
        )

        await hass.services.async_call(
            "button",
            "press",
            {"entity_id": "button.generator_clear_maintenance_alert"},
            blocking=True,
        )
        await hass.async_block_till_done()

        mock_clear.assert_awaited_once_with(12345)
        mock_invalidate.assert_called_once_with("12345")
        assert (
            hass.states.get("binary_sensor.generator_maintenance_alert").state == "off"
        )
        assert (
            ir.async_get(hass).async_get_issue(
                DOMAIN, f"maintenance_due_{entry.entry_id}_12345"
            )
            is None
        )


async def test_clear_maintenance_alert_error_handling(hass: HomeAssistant) -> None:
    """Missing apparatus, shutdown, reauth, and API errors surface cleanly as HomeAssistantError."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="clear_err",
        data={
            CONF_USERNAME: "user@example.com",
            CONF_REFRESH_TOKEN: "rt",
            CONF_DPOP_PEM: DPoPKey.generate().to_pem_str(),
        },
    )
    entry.add_to_hass(hass)

    api = MagicMock()
    api.clear_maintenance_alert = AsyncMock(
        side_effect=SessionExpiredException("HTTP 403", status_code=403)
    )
    coordinator = GeneracDataUpdateCoordinator(hass, api, entry)

    # Missing device in coordinator.data
    coordinator.data = {}
    with pytest.raises(HomeAssistantError) as exc_info:
        await coordinator.async_clear_maintenance_alert("12345")
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "clear_maintenance_alert_unavailable"
    assert exc_info.value.translation_placeholders == {"device_id": "12345"}

    # API 403 failure surfaces as translated HomeAssistantError without raw upstream payload
    coordinator.data = {"12345": _make_item(DEVICE_TYPE_GENERATOR)}
    with pytest.raises(HomeAssistantError) as exc_info:
        await coordinator.async_clear_maintenance_alert("12345")
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "clear_maintenance_alert_failed"
    assert not exc_info.value.translation_placeholders

    # RuntimeError and non-OSError aiohttp.ClientError surface as translated HomeAssistantError
    for exc in (RuntimeError("auth0 500"), aiohttp.ClientError("bad payload")):
        api.clear_maintenance_alert = AsyncMock(side_effect=exc)
        with pytest.raises(HomeAssistantError) as exc_info:
            await coordinator.async_clear_maintenance_alert("12345")
        assert exc_info.value.translation_domain == DOMAIN
        assert exc_info.value.translation_key == "clear_maintenance_alert_failed"

    # InvalidCredentialsException triggers HA reauth flow and raises translated HomeAssistantError
    api.clear_maintenance_alert = AsyncMock(
        side_effect=InvalidCredentialsException("invalid_grant")
    )
    with (
        patch.object(entry, "async_start_reauth") as mock_reauth,
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await coordinator.async_clear_maintenance_alert("12345")
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "clear_maintenance_alert_auth_failed"
    mock_reauth.assert_called_once_with(hass)

    # Shutdown coordinator refuses clear_maintenance_alert
    await coordinator.async_shutdown()
    with pytest.raises(HomeAssistantError) as exc_info:
        await coordinator.async_clear_maintenance_alert("12345")
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "clear_maintenance_alert_shutting_down"

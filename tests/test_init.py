"""Test generac setup process."""
import asyncio
import json
import re
from pathlib import Path
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest
import voluptuous as vol
from custom_components.generac import async_reload_entry
from custom_components.generac import async_setup_entry
from custom_components.generac import async_unload_entry
from custom_components.generac.auth import DPoPKey
from custom_components.generac.auth import GeneracAuth
from custom_components.generac.const import CONF_DPOP_PEM
from custom_components.generac.const import CONF_OPTIONS
from custom_components.generac.const import CONF_PASSWORD
from custom_components.generac.const import CONF_REFRESH_TOKEN
from custom_components.generac.const import CONF_TOKEN_ISSUED_AT
from custom_components.generac.const import CONF_USERNAME
from custom_components.generac.const import DEFAULT_BOOST_DURATION_MINUTES
from custom_components.generac.const import DOMAIN
from custom_components.generac.const import SERVICE_BOOST_POLLING
from custom_components.generac.const import STARTUP_MESSAGE
from custom_components.generac.const import VERSION
from custom_components.generac.coordinator import GeneracDataUpdateCoordinator
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import aiohttp_client
from homeassistant.helpers import service as ha_service
from homeassistant.util.yaml import load_yaml_dict
from pytest_homeassistant_custom_component.common import MockConfigEntry


def _make_mock_config():
    """Build a valid v1 entry with a real DPoP PEM."""
    return {
        CONF_USERNAME: "user@example.com",
        CONF_REFRESH_TOKEN: "fake-refresh-token",
        CONF_DPOP_PEM: DPoPKey.generate().to_pem_str(),
    }


async def test_setup_unload_and_reload_entry(hass: HomeAssistant, bypass_get_data):
    """Test entry setup and unload."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=_make_mock_config(), entry_id="test"
    )
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert DOMAIN in hass.data and config_entry.entry_id in hass.data[DOMAIN]

    assert await async_reload_entry(hass, config_entry) is None
    await hass.async_block_till_done()
    assert DOMAIN in hass.data and config_entry.entry_id in hass.data[DOMAIN]

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.entry_id not in hass.data[DOMAIN]


async def test_setup_entry_exception(hass: HomeAssistant, error_on_get_data):
    """Test config entry not ready when API errors."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=_make_mock_config(), entry_id="test"
    )
    config_entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert config_entry.error_reason_translation_key == "update_failed"
    assert config_entry.error_reason_translation_placeholders is None


async def test_setup_entry_missing_refresh_token(hass: HomeAssistant):
    """Missing refresh_token in entry data should trigger reauth."""
    bad = _make_mock_config()
    del bad[CONF_REFRESH_TOKEN]
    config_entry = MockConfigEntry(domain=DOMAIN, data=bad, entry_id="test")
    config_entry.add_to_hass(hass)

    with pytest.raises(ConfigEntryAuthFailed) as exc_info:
        await async_setup_entry(hass, config_entry)
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "missing_credentials"


async def test_setup_entry_missing_pem(hass: HomeAssistant):
    """Missing DPoP PEM in entry data should trigger reauth."""
    bad = _make_mock_config()
    del bad[CONF_DPOP_PEM]
    config_entry = MockConfigEntry(domain=DOMAIN, data=bad, entry_id="test")
    config_entry.add_to_hass(hass)

    with pytest.raises(ConfigEntryAuthFailed) as exc_info:
        await async_setup_entry(hass, config_entry)
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "missing_credentials"


async def test_setup_entry_corrupt_pem(hass: HomeAssistant):
    """Corrupt PEM string should trigger reauth, not crash."""
    bad = _make_mock_config()
    bad[CONF_DPOP_PEM] = "not-a-pem"
    config_entry = MockConfigEntry(domain=DOMAIN, data=bad, entry_id="test")
    config_entry.add_to_hass(hass)

    with pytest.raises(ConfigEntryAuthFailed) as exc_info:
        await async_setup_entry(hass, config_entry)
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "unreadable_credentials"


async def test_setup_entry_existing_domain(hass: HomeAssistant, bypass_get_data):
    """Test entry setup with existing domain data."""
    hass.data[DOMAIN] = {"existing_entry": "data"}
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=_make_mock_config(), entry_id="test"
    )
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert DOMAIN in hass.data and config_entry.entry_id in hass.data[DOMAIN]
    assert "existing_entry" in hass.data[DOMAIN]


async def test_unload_entry_failed(hass: HomeAssistant, bypass_get_data):
    """Test entry unload failed."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=_make_mock_config(), entry_id="test"
    )
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    with patch(
        "homeassistant.config_entries.ConfigEntries.async_unload_platforms",
        return_value=False,
    ):
        assert not await async_unload_entry(hass, config_entry)
        assert config_entry.entry_id in hass.data[DOMAIN]


async def test_setup_entry_persist_callback_registered(hass, bypass_get_data):
    """Setup wires the entry-update persist callback into GeneracAuth."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=_make_mock_config(), entry_id="test"
    )
    config_entry.add_to_hass(hass)

    captured = {}

    def fake_from_storage(session, refresh_token, pem_str, email=None):
        auth = type("FakeAuth", (), {})()
        auth.set_refresh_token_persist_callback = lambda cb: captured.setdefault(
            "cb", cb
        )
        return auth

    with patch(
        "custom_components.generac.GeneracAuth.from_storage",
        side_effect=fake_from_storage,
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
    assert callable(captured.get("cb"))


async def test_setup_entry_invalid_credentials_raises_auth_failed(hass):
    """First refresh raising InvalidCredentialsException → ConfigEntryAuthFailed."""
    from custom_components.generac.api import InvalidCredentialsException

    config_entry = MockConfigEntry(
        domain=DOMAIN, data=_make_mock_config(), entry_id="test"
    )
    config_entry.add_to_hass(hass)

    async def boom(self):
        raise InvalidCredentialsException("nope")

    with patch(
        "custom_components.generac.coordinator.GeneracDataUpdateCoordinator.async_config_entry_first_refresh",
        boom,
    ), pytest.raises(ConfigEntryAuthFailed) as exc_info:
        await async_setup_entry(hass, config_entry)
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "auth_failed"
    assert exc_info.value.translation_placeholders is None
    assert isinstance(exc_info.value.__cause__, InvalidCredentialsException)


async def test_setup_entry_invalid_grant_raises_auth_failed(hass):
    """First refresh raising InvalidGrantError → ConfigEntryAuthFailed."""
    from custom_components.generac.auth import InvalidGrantError

    config_entry = MockConfigEntry(
        domain=DOMAIN, data=_make_mock_config(), entry_id="test"
    )
    config_entry.add_to_hass(hass)

    async def boom(self):
        raise InvalidGrantError("revoked")

    with patch(
        "custom_components.generac.coordinator.GeneracDataUpdateCoordinator.async_config_entry_first_refresh",
        boom,
    ), pytest.raises(ConfigEntryAuthFailed) as exc_info:
        await async_setup_entry(hass, config_entry)
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "auth_failed"
    assert exc_info.value.translation_placeholders is None
    assert isinstance(exc_info.value.__cause__, InvalidGrantError)


async def test_setup_entry_unexpected_first_refresh_error_raises_not_ready(hass):
    """Unexpected exception during first refresh raises translated ConfigEntryNotReady."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=_make_mock_config(), entry_id="test"
    )
    config_entry.add_to_hass(hass)

    async def boom(self):
        raise RuntimeError("boom")

    with patch(
        "custom_components.generac.coordinator.GeneracDataUpdateCoordinator.async_config_entry_first_refresh",
        boom,
    ), pytest.raises(ConfigEntryNotReady) as exc_info:
        await async_setup_entry(hass, config_entry)
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "setup_failed"
    assert exc_info.value.translation_placeholders is None
    assert isinstance(exc_info.value.__cause__, RuntimeError)


async def test_token_rotation_persists_without_reloading_entry(
    hass: HomeAssistant, bypass_get_data
):
    """Rotating the refresh token persists it without reloading the entry."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=_make_mock_config(), entry_id="test"
    )
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = hass.data[DOMAIN][config_entry.entry_id]
    session = coordinator.api._session

    with patch.object(
        hass.config_entries,
        "async_reload",
        wraps=hass.config_entries.async_reload,
    ) as mock_reload:
        await coordinator.api._auth._rt_persist_cb("rotated-rt")
        await hass.async_block_till_done()

    assert config_entry.data[CONF_REFRESH_TOKEN] == "rotated-rt"
    mock_reload.assert_not_called()
    assert hass.data[DOMAIN][config_entry.entry_id] is coordinator
    assert not session.closed


async def test_auto_relogin_persists_without_reloading_entry(
    hass: HomeAssistant, bypass_get_data
):
    """Silent auto-relogin persists new credentials without reloading."""
    data = {**_make_mock_config(), CONF_PASSWORD: "secret"}
    config_entry = MockConfigEntry(domain=DOMAIN, data=data, entry_id="test")
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = hass.data[DOMAIN][config_entry.entry_id]
    session = coordinator.api._session
    fresh_auth = GeneracAuth(
        session, "relogin-rt", DPoPKey.generate(), email="user@example.com"
    )

    with patch.object(
        hass.config_entries,
        "async_reload",
        wraps=hass.config_entries.async_reload,
    ) as mock_reload:
        await coordinator.api._auth._relogin_cb(fresh_auth)
        await hass.async_block_till_done()

    assert config_entry.data[CONF_REFRESH_TOKEN] == "relogin-rt"
    assert config_entry.data[CONF_DPOP_PEM] == fresh_auth.pem_str
    assert isinstance(config_entry.data[CONF_TOKEN_ISSUED_AT], float)
    mock_reload.assert_not_called()
    assert hass.data[DOMAIN][config_entry.entry_id] is coordinator
    assert not session.closed


async def test_options_update_still_reloads_after_token_rotation(
    hass: HomeAssistant, bypass_get_data
):
    """Option updates still trigger a reload after background token persistence."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=_make_mock_config(), entry_id="test"
    )
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = hass.data[DOMAIN][config_entry.entry_id]
    with patch.object(
        hass.config_entries,
        "async_reload",
        wraps=hass.config_entries.async_reload,
    ) as mock_reload:
        await coordinator.api._auth._rt_persist_cb("rotated-rt")
        await hass.async_block_till_done()
        mock_reload.assert_not_called()

        hass.config_entries.async_update_entry(
            config_entry, options={"scan_interval": 300}
        )
        await hass.async_block_till_done()

    mock_reload.assert_called_once_with(config_entry.entry_id)


async def test_first_refresh_token_rotation_does_not_suppress_later_reload(
    hass: HomeAssistant,
):
    """Token rotation during initial setup must not suppress later reloads."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=_make_mock_config(), entry_id="test"
    )
    config_entry.add_to_hass(hass)

    async def rotate_on_first_refresh(self):
        await self.api._auth._rt_persist_cb("rotated-during-setup")
        self.last_update_success = True

    with patch.object(
        GeneracDataUpdateCoordinator,
        "async_config_entry_first_refresh",
        rotate_on_first_refresh,
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    coordinator = hass.data[DOMAIN][config_entry.entry_id]
    assert coordinator.pending_credential_updates == 0
    assert config_entry.data[CONF_REFRESH_TOKEN] == "rotated-during-setup"

    with patch.object(
        hass.config_entries,
        "async_reload",
        wraps=hass.config_entries.async_reload,
    ) as mock_reload:
        hass.config_entries.async_update_entry(
            config_entry,
            data={**config_entry.data, CONF_REFRESH_TOKEN: "external-rt"},
        )
        await hass.async_block_till_done()

    mock_reload.assert_called_once_with(config_entry.entry_id)


async def test_setup_entry_installs_bundled_blueprints(
    hass: HomeAssistant,
    bypass_get_data,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Setup copies bundled automation blueprints into HA config blueprints dir."""
    monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=_make_mock_config(), entry_id="bp_setup_test"
    )
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    bp_dir = Path(hass.config.path("blueprints", "automation", DOMAIN))
    assert bp_dir == tmp_path / "blueprints" / "automation" / DOMAIN
    assert sorted(p.name for p in bp_dir.glob("*.yaml")) == [
        "generac_fault_dealer_alert.yaml",
        "generac_outage_load_shedding.yaml",
        "generac_storm_readiness_digest.yaml",
    ]


async def test_setup_entry_survives_blueprint_install_oserror(
    hass: HomeAssistant, bypass_get_data
):
    """Read-only config blueprint dirs log a warning rather than aborting setup."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=_make_mock_config(), entry_id="bp_oserror_test"
    )
    config_entry.add_to_hass(hass)

    with patch(
        "custom_components.generac.install_bundled_blueprints",
        side_effect=OSError("read-only filesystem"),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
    assert config_entry.entry_id in hass.data[DOMAIN]


async def test_boost_polling_service_registration_targeting_and_unload(
    hass: HomeAssistant, bypass_get_data
):
    """boost_polling service registers idempotently, targets entries, and unloads cleanly."""
    hass.data[DOMAIN] = {"existing_entry": "data"}
    entry1 = MockConfigEntry(
        domain=DOMAIN,
        data=_make_mock_config(),
        entry_id="entry_one",
        unique_id="one@example.com",
    )
    entry2 = MockConfigEntry(
        domain=DOMAIN,
        data=_make_mock_config(),
        entry_id="entry_two",
        unique_id="two@example.com",
    )
    entry1.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry1.entry_id)
    assert hass.services.has_service(DOMAIN, SERVICE_BOOST_POLLING)

    # Second entry setup on same domain is idempotent.
    entry2.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry2.entry_id)
    assert hass.services.has_service(DOMAIN, SERVICE_BOOST_POLLING)

    coord1 = hass.data[DOMAIN][entry1.entry_id]
    coord2 = hass.data[DOMAIN][entry2.entry_id]

    with patch.object(
        coord1, "async_trigger_boost", new_callable=AsyncMock
    ) as boost1, patch.object(
        coord2, "async_trigger_boost", new_callable=AsyncMock
    ) as boost2:
        # Without entry_id: boosts all loaded coordinators with default duration.
        await hass.services.async_call(DOMAIN, SERVICE_BOOST_POLLING, {}, blocking=True)
        boost1.assert_awaited_once_with(DEFAULT_BOOST_DURATION_MINUTES * 60)
        boost2.assert_awaited_once_with(DEFAULT_BOOST_DURATION_MINUTES * 60)

        boost1.reset_mock()
        boost2.reset_mock()

        # With entry_id + duration_minutes: boosts only matching entry.
        await hass.services.async_call(
            DOMAIN,
            SERVICE_BOOST_POLLING,
            {"entry_id": entry1.entry_id, "duration_minutes": 15},
            blocking=True,
        )
        boost1.assert_awaited_once_with(15 * 60)
        boost2.assert_not_called()

        boost1.reset_mock()

        # Unknown entry_id: no coordinators boosted and no crash.
        await hass.services.async_call(
            DOMAIN,
            SERVICE_BOOST_POLLING,
            {"entry_id": "missing_entry"},
            blocking=True,
        )
        boost1.assert_not_called()
        boost2.assert_not_called()

    # Schema validation rejects out-of-range duration_minutes.
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_BOOST_POLLING,
            {"duration_minutes": 0},
            blocking=True,
        )
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_BOOST_POLLING,
            {"duration_minutes": 121},
            blocking=True,
        )

    # Unloading one entry keeps the service registered while the other remains.
    assert await hass.config_entries.async_unload(entry1.entry_id)
    assert hass.services.has_service(DOMAIN, SERVICE_BOOST_POLLING)

    # Unloading the last coordinator removes the service despite non-coordinator domain keys.
    assert await hass.config_entries.async_unload(entry2.entry_id)
    assert not hass.services.has_service(DOMAIN, SERVICE_BOOST_POLLING)
    assert hass.data[DOMAIN]["existing_entry"] == "data"


async def test_services_yaml_schema_and_descriptions(
    hass: HomeAssistant, bypass_get_data
):
    """services.yaml validates cleanly against Home Assistant's service schema."""
    services_path = (
        Path(__file__).resolve().parents[1]
        / "custom_components"
        / "generac"
        / "services.yaml"
    )
    raw = load_yaml_dict(str(services_path))
    parsed = ha_service._SERVICES_SCHEMA(raw)
    assert SERVICE_BOOST_POLLING in parsed
    assert set(parsed[SERVICE_BOOST_POLLING]["fields"]) == {
        "duration_minutes",
        "entry_id",
    }

    entry = MockConfigEntry(domain=DOMAIN, data=_make_mock_config(), entry_id="test")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    descriptions = await ha_service.async_get_all_descriptions(hass)
    assert SERVICE_BOOST_POLLING in descriptions[DOMAIN]
    assert set(descriptions[DOMAIN][SERVICE_BOOST_POLLING]["fields"]) == {
        "duration_minutes",
        "entry_id",
    }


async def test_platform_toggles_setup_reload_and_unload(hass: HomeAssistant):
    """Platform checkboxes filter forwarded platforms and toggle cleanly on reload."""
    from custom_components.generac.const import DEVICE_TYPE_GENERATOR
    from custom_components.generac.const import PLATFORMS
    from custom_components.generac.models import Apparatus
    from custom_components.generac.models import ApparatusDetail
    from custom_components.generac.models import Item
    from custom_components.generac.models import Weather
    from homeassistant.helpers import entity_registry as er

    gen_item = Item(
        apparatus=Apparatus(
            apparatusId=12345,
            name="Home Gen",
            type=DEVICE_TYPE_GENERATOR,
            weather=Weather(
                iconCode=1,
                temperature=Weather.Temperature(value=70.0, unit="F", unitType=1),
            ),
        ),
        apparatusDetail=ApparatusDetail(
            apparatusId=12345,
            name="Home Gen",
            apparatusStatus=1,
            heroImageUrl="https://example.com/gen.png",
        ),
    )

    with patch(
        "custom_components.generac.api.GeneracApiClient.async_get_data",
        AsyncMock(return_value={"12345": gen_item}),
    ):
        entry = MockConfigEntry(
            domain=DOMAIN,
            data=_make_mock_config(),
            options={"button": False, "weather": False, "sensor": None},
            entry_id="platform_toggle_test",
        )
        entry.add_to_hass(hass)

        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        coordinator = hass.data[DOMAIN][entry.entry_id]
        assert coordinator.loaded_platforms == ["binary_sensor", "sensor", "image"]
        registry = er.async_get(hass)
        domains = {
            e.domain
            for e in er.async_entries_for_config_entry(registry, entry.entry_id)
        }
        assert domains == {"binary_sensor", "sensor", "image"}

        # Toggling button back on and image off unloads old platforms cleanly and loads new set
        hass.config_entries.async_update_entry(
            entry,
            options={"button": True, "weather": False, "image": False},
        )
        await hass.async_block_till_done()
        coordinator2 = hass.data[DOMAIN][entry.entry_id]
        assert coordinator2.loaded_platforms == ["binary_sensor", "sensor", "button"]
        assert hass.states.get("button.home_gen_outage_boost_poll") is not None
        assert hass.states.get("weather.home_gen_weather") is None

        assert await hass.config_entries.async_unload(entry.entry_id)
        assert entry.entry_id not in hass.data[DOMAIN]

        # All platforms disabled still sets up and unloads cleanly without errors
        all_disabled_entry = MockConfigEntry(
            domain=DOMAIN,
            data=_make_mock_config(),
            options={platform: False for platform in PLATFORMS},
            entry_id="all_disabled_test",
        )
        all_disabled_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(all_disabled_entry.entry_id)
        await hass.async_block_till_done()
        assert hass.data[DOMAIN][all_disabled_entry.entry_id].loaded_platforms == []
        assert await hass.config_entries.async_unload(all_disabled_entry.entry_id)
        assert all_disabled_entry.entry_id not in hass.data[DOMAIN]


def test_manifest_and_const_version_match():
    """manifest.json uses 3-part SemVer matching const.VERSION and STARTUP_MESSAGE."""
    manifest_path = (
        Path(__file__).resolve().parents[1]
        / "custom_components"
        / "generac"
        / "manifest.json"
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    version = manifest["version"]
    assert re.fullmatch(r"\d+\.\d+\.\d+", version), version
    assert VERSION == version
    assert f"Version: {version}" in STARTUP_MESSAGE


def test_translations_parity_and_options_coverage():
    """All locales match en.json keys/placeholders and mirror CONF_OPTIONS."""

    def _flatten(data: dict, prefix: str = "") -> dict[str, str]:
        flat: dict[str, str] = {}
        for key, value in data.items():
            path = f"{prefix}.{key}" if prefix else key
            if isinstance(value, dict):
                flat.update(_flatten(value, path))
            else:
                flat[path] = value
        return flat

    def _placeholders(text: str) -> set[str]:
        return set(re.findall(r"\{([a-zA-Z0-9_]+)\}", text))

    translations_dir = (
        Path(__file__).resolve().parents[1]
        / "custom_components"
        / "generac"
        / "translations"
    )
    from custom_components.generac import binary_sensor
    from custom_components.generac import button
    from custom_components.generac import image
    from custom_components.generac import sensor
    from custom_components.generac import weather
    from custom_components.generac.entity import GeneracEntity
    from custom_components.generac.issues import ISSUE_LOW_BATTERY_VOLTAGE
    from custom_components.generac.issues import ISSUE_MISSED_EXERCISE
    from custom_components.generac.issues import ISSUE_SUBSCRIPTION_DUNNING
    from custom_components.generac.issues import TRANSLATION_KEY_MAINTENANCE_DUE_ALERT
    from custom_components.generac.issues import TRANSLATION_KEY_MAINTENANCE_DUE_BOTH
    from custom_components.generac.issues import TRANSLATION_KEY_MAINTENANCE_DUE_TIMER

    en_data = json.loads((translations_dir / "en.json").read_text(encoding="utf-8"))
    en_flat = _flatten(en_data)
    expected_issues = {
        "refresh_token_expiring",
        ISSUE_LOW_BATTERY_VOLTAGE,
        ISSUE_MISSED_EXERCISE,
        ISSUE_SUBSCRIPTION_DUNNING,
        TRANSLATION_KEY_MAINTENANCE_DUE_BOTH,
        TRANSLATION_KEY_MAINTENANCE_DUE_TIMER,
        TRANSLATION_KEY_MAINTENANCE_DUE_ALERT,
    }
    expected_mfa_steps = {"mfa", "mfa_sms", "mfa_otp", "mfa_email"}
    expected_exceptions = {
        "missing_credentials",
        "unreadable_credentials",
        "auth_failed",
        "setup_failed",
        "initial_refresh_failed",
        "api_session_error",
        "communication_error",
        "update_failed",
        "clear_maintenance_alert_shutting_down",
        "clear_maintenance_alert_unavailable",
        "clear_maintenance_alert_auth_failed",
        "clear_maintenance_alert_failed",
    }
    re_translation_key = re.compile(r"^(?!.+[_-]{2})(?![_-])[a-z0-9-_]+(?<![_-])$")
    entity_platforms = {
        "binary_sensor": binary_sensor,
        "button": button,
        "image": image,
        "sensor": sensor,
        "weather": weather,
    }
    expected_entities = {
        platform: {
            obj.entity_key
            for obj in vars(module).values()
            if isinstance(obj, type)
            and issubclass(obj, GeneracEntity)
            and obj is not GeneracEntity
        }
        for platform, module in entity_platforms.items()
    }
    expected_enum_states = {
        "status": set(sensor.StatusSensor.options),
        "device_type": set(sensor.DeviceTypeSensor.options),
        "fuel_type": set(sensor.FuelTypeSensor.options),
        "oil_level": set(sensor.OilLevelSensor.options),
        "exercise_schedule": set(sensor.ExerciseScheduleSensor.options),
    }

    for path in sorted(translations_dir.glob("*.json")):
        locale_data = json.loads(path.read_text(encoding="utf-8"))
        locale_flat = _flatten(locale_data)
        assert set(locale_flat) == set(en_flat), path.name
        assert expected_mfa_steps.issubset(locale_data["config"]["step"]), path.name
        assert set(locale_data["options"]["step"]["user"]["data"]) == set(
            CONF_OPTIONS
        ), path.name
        assert set(locale_data["issues"]) == expected_issues, path.name
        assert set(locale_data["exceptions"]) == expected_exceptions, path.name
        assert set(locale_data["entity"]) == set(expected_entities), path.name
        for platform, keys in expected_entities.items():
            assert (
                set(locale_data["entity"][platform]) == keys
            ), f"{path.name}:{platform}"
            for entity_key in keys:
                assert re_translation_key.match(
                    entity_key
                ), f"{path.name}:{platform}.{entity_key}"
                assert locale_data["entity"][platform][entity_key][
                    "name"
                ], f"{path.name}:{platform}.{entity_key}"
        for sensor_key, states in expected_enum_states.items():
            translated_states = locale_data["entity"]["sensor"][sensor_key]["state"]
            assert "unknown" not in states, f"{path.name}:sensor.{sensor_key}"
            assert set(translated_states) == states, f"{path.name}:sensor.{sensor_key}"
            for state_key in translated_states:
                assert re_translation_key.match(
                    state_key
                ), f"{path.name}:sensor.{sensor_key}.{state_key}"
        for key, en_text in en_flat.items():
            assert _placeholders(locale_flat[key]) == _placeholders(
                en_text
            ), f"{path.name}:{key}"


async def test_client_session_reuses_ha_shared_session_and_survives_reload(
    hass: HomeAssistant, bypass_get_data
):
    """Integration uses HA's shared ClientSession so reloads/unloads never close it."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=_make_mock_config(), entry_id="shared_session_test"
    )
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    shared_session = aiohttp_client.async_get_clientsession(hass)
    coordinator = hass.data[DOMAIN][config_entry.entry_id]
    assert coordinator.api._session is shared_session
    assert coordinator.api._auth._session is shared_session
    assert not shared_session.closed

    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    new_coordinator = hass.data[DOMAIN][config_entry.entry_id]
    assert new_coordinator is not coordinator
    assert coordinator.is_shutdown is True
    assert new_coordinator.api._session is shared_session
    assert not shared_session.closed

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert new_coordinator.is_shutdown is True
    assert not shared_session.closed


async def test_in_flight_poll_survives_reload_without_session_closed(
    hass: HomeAssistant, bypass_get_data
):
    """An in-flight API poll does not hit Session is closed when an entry reloads."""
    from custom_components.generac.const import ALLOWED_DEVICES

    config_entry = MockConfigEntry(
        domain=DOMAIN, data=_make_mock_config(), entry_id="inflight_reload_test"
    )
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    old_coordinator = hass.data[DOMAIN][config_entry.entry_id]
    session = old_coordinator.api._session
    old_coordinator.api._auth.ensure_access_token = AsyncMock(return_value="at-live")

    details_entered = asyncio.Event()
    resume_details = asyncio.Event()

    def _make_response(payload):
        resp = AsyncMock(status=200)
        resp.json = AsyncMock(return_value=payload)
        return resp

    def _guarded_get(url, **kwargs):
        if session.closed:
            raise RuntimeError("Session is closed")
        cm = MagicMock()
        if url.endswith("/Apparatus/list"):

            async def _enter_list():
                return _make_response(
                    [
                        {
                            "apparatusId": 1,
                            "name": "Home Gen",
                            "type": ALLOWED_DEVICES[0],
                        }
                    ]
                )

            cm.__aenter__ = AsyncMock(side_effect=_enter_list)
        else:

            async def _enter_details():
                details_entered.set()
                await resume_details.wait()
                if session.closed:
                    raise RuntimeError("Session is closed")
                return _make_response({"name": "Home Gen", "apparatusStatus": 1})

            cm.__aenter__ = AsyncMock(side_effect=_enter_details)
        cm.__aexit__ = AsyncMock(return_value=None)
        return cm

    with patch.object(session, "get", side_effect=_guarded_get):
        poll_task = asyncio.create_task(old_coordinator.api.get_device_data())
        try:
            await details_entered.wait()

            # Reload entry via options update while the old poll is suspended mid-flight.
            hass.config_entries.async_update_entry(
                config_entry, options={"scan_interval": 300}
            )
            await hass.async_block_till_done()
            assert old_coordinator.is_shutdown is True
            assert hass.data[DOMAIN][config_entry.entry_id] is not old_coordinator
            assert not session.closed
        finally:
            resume_details.set()
        items = await poll_task

    assert "1" in items
    assert items["1"].apparatus.name == "Home Gen"


async def test_stale_persist_rt_ignored_after_unload_and_on_dpop_change(
    hass: HomeAssistant, bypass_get_data
):
    """Stale _persist_rt callbacks skip no-op writes, DPoP key swaps, and post-unload calls."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=_make_mock_config(), entry_id="stale_rt_test"
    )
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = hass.data[DOMAIN][config_entry.entry_id]
    old_persist_rt = coordinator.api._auth._rt_persist_cb
    initial_rt = config_entry.data[CONF_REFRESH_TOKEN]

    # 1. No-op update (identical RT) decrements pending counter cleanly without reload.
    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as mock_reload:
        await old_persist_rt(initial_rt)
        await hass.async_block_till_done()
    assert coordinator.pending_credential_updates == 0
    mock_reload.assert_not_called()

    # 2. Pre-unload DPoP key swap (simulating reauth writing fresh credentials before
    #    reload runs): old _persist_rt must NOT pair its stale RT with the new DPoP key.
    reauth_pem = DPoPKey.generate().to_pem_str()
    with patch.object(
        hass.config_entries, "async_reload", new_callable=AsyncMock
    ) as mock_reload:
        hass.config_entries.async_update_entry(
            config_entry,
            data={
                **config_entry.data,
                CONF_REFRESH_TOKEN: "reauth-rt",
                CONF_DPOP_PEM: reauth_pem,
            },
        )
        # Invoke stale callback BEFORE the reload task runs.
        await old_persist_rt("stale-rotated-rt")
        await hass.async_block_till_done()
    assert config_entry.data[CONF_REFRESH_TOKEN] == "reauth-rt"
    assert config_entry.data[CONF_DPOP_PEM] == reauth_pem
    mock_reload.assert_awaited_once_with(config_entry.entry_id)

    # 3. Post-unload: old _persist_rt bails out via _is_coordinator_active().
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    await old_persist_rt("post-unload-rt")
    assert config_entry.data[CONF_REFRESH_TOKEN] == "reauth-rt"


async def test_auto_relogin_updates_expected_pem_and_rejects_stale_relogin(
    hass: HomeAssistant, bypass_get_data
):
    """Auto-relogin updates expected_pem on success and skips stale pre/post-unload writes."""
    data = {**_make_mock_config(), CONF_PASSWORD: "secret"}
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=data, entry_id="relogin_guard_test"
    )
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = hass.data[DOMAIN][config_entry.entry_id]
    session = coordinator.api._session
    old_relogin_cb = coordinator.api._auth._relogin_cb
    old_rt_cb = coordinator.api._auth._rt_persist_cb

    # 1. Legitimate auto-relogin persists new key and updates expected_pem so a
    #    subsequent RT rotation bound to that new key still persists cleanly.
    fresh_1 = GeneracAuth(
        session, "relogin-rt-1", DPoPKey.generate(), email="user@example.com"
    )
    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as mock_reload:
        await old_relogin_cb(fresh_1)
        await hass.async_block_till_done()
        await old_rt_cb("rotated-after-relogin")
        await hass.async_block_till_done()
    assert config_entry.data[CONF_REFRESH_TOKEN] == "rotated-after-relogin"
    assert config_entry.data[CONF_DPOP_PEM] == fresh_1.pem_str
    mock_reload.assert_not_called()

    # 2. Pre-unload external reauth replaces DPoP PEM: stale relogin must not clobber it.
    reauth_pem = DPoPKey.generate().to_pem_str()
    stale_fresh = GeneracAuth(
        session, "stale-relogin-rt", DPoPKey.generate(), email="user@example.com"
    )
    with patch.object(
        hass.config_entries, "async_reload", new_callable=AsyncMock
    ) as mock_reload:
        hass.config_entries.async_update_entry(
            config_entry,
            data={
                **config_entry.data,
                CONF_REFRESH_TOKEN: "reauth-rt",
                CONF_DPOP_PEM: reauth_pem,
            },
        )
        await old_relogin_cb(stale_fresh)
        await hass.async_block_till_done()
    assert config_entry.data[CONF_REFRESH_TOKEN] == "reauth-rt"
    assert config_entry.data[CONF_DPOP_PEM] == reauth_pem
    mock_reload.assert_awaited_once_with(config_entry.entry_id)

    # 3. Post-unload: stale relogin bails out without mutating entry data.
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    await old_relogin_cb(stale_fresh)
    assert config_entry.data[CONF_REFRESH_TOKEN] == "reauth-rt"
    assert config_entry.data[CONF_DPOP_PEM] == reauth_pem


async def test_concurrent_reload_deduplicates_while_reload_in_progress(
    hass: HomeAssistant, bypass_get_data
):
    """A duplicate async_reload_entry call while a reload is in flight is skipped."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=_make_mock_config(), entry_id="reload_dedup_test"
    )
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = hass.data[DOMAIN][config_entry.entry_id]
    entered = asyncio.Event()
    release = asyncio.Event()
    real_reload = hass.config_entries.async_reload

    async def _slow_reload(entry_id: str) -> bool:
        entered.set()
        await release.wait()
        return await real_reload(entry_id)

    with patch.object(
        hass.config_entries, "async_reload", side_effect=_slow_reload
    ) as mock_reload:
        task1 = hass.async_create_task(async_reload_entry(hass, config_entry))
        await entered.wait()
        assert coordinator.reload_in_progress is True

        # Second concurrent call deterministically hits reload_in_progress guard.
        await async_reload_entry(hass, config_entry)
        release.set()
        await task1

    mock_reload.assert_awaited_once_with(config_entry.entry_id)
    assert hass.data[DOMAIN][config_entry.entry_id] is not coordinator


async def test_stale_update_listener_ignored_after_coordinator_replaced(
    hass: HomeAssistant, bypass_get_data
):
    """A queued update listener from a replaced setup is a no-op."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=_make_mock_config(), entry_id="stale_listener_test"
    )
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    stale_listener = config_entry.update_listeners[-1]
    old_coordinator = hass.data[DOMAIN][config_entry.entry_id]

    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.data[DOMAIN][config_entry.entry_id] is not old_coordinator

    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as mock_reload:
        await stale_listener(hass, config_entry)
    mock_reload.assert_not_called()


async def test_failed_reload_resets_reload_in_progress_for_subsequent_reload(
    hass: HomeAssistant, bypass_get_data
):
    """When reload fails without replacing coordinator, reload_in_progress resets."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=_make_mock_config(), entry_id="failed_reload_reset_test"
    )
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    old_coordinator = hass.data[DOMAIN][config_entry.entry_id]

    with patch.object(
        hass.config_entries,
        "async_reload",
        AsyncMock(side_effect=RuntimeError("transient reload failure")),
    ), pytest.raises(RuntimeError, match="transient reload failure"):
        await async_reload_entry(hass, config_entry)
    assert hass.data[DOMAIN][config_entry.entry_id] is old_coordinator
    assert old_coordinator.reload_in_progress is False

    # Subsequent reload succeeds now that reload_in_progress was reset.
    await async_reload_entry(hass, config_entry)
    await hass.async_block_till_done()
    assert hass.data[DOMAIN][config_entry.entry_id] is not old_coordinator


async def test_background_persist_coalesced_with_options_update_reloads_once(
    hass: HomeAssistant, bypass_get_data
):
    """Background RT rotation coalesced with an options update triggers one reload."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=_make_mock_config(), entry_id="coalesced_reload_test"
    )
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = hass.data[DOMAIN][config_entry.entry_id]
    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as mock_reload:
        await coordinator.api._auth._rt_persist_cb("rotated-rt")
        hass.config_entries.async_update_entry(
            config_entry, options={"scan_interval": 300}
        )
        await hass.async_block_till_done()

    mock_reload.assert_called_once_with(config_entry.entry_id)
    assert config_entry.data[CONF_REFRESH_TOKEN] == "rotated-rt"
    assert config_entry.options["scan_interval"] == 300


async def test_unload_entry_missing_domain_key_does_not_keyerror(hass: HomeAssistant):
    """Unloading when hass.data has no DOMAIN key completes cleanly without KeyError."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=_make_mock_config(), entry_id="missing_domain_test"
    )
    config_entry.add_to_hass(hass)
    hass.data.pop(DOMAIN, None)

    with patch(
        "homeassistant.config_entries.ConfigEntries.async_unload_platforms",
        return_value=True,
    ):
        assert await async_unload_entry(hass, config_entry) is True


async def test_setup_entry_first_refresh_last_update_success_false(
    hass: HomeAssistant,
):
    """Setup raises ConfigEntryNotReady if first refresh completes with last_update_success=False."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=_make_mock_config(), entry_id="first_refresh_false_test"
    )
    config_entry.add_to_hass(hass)

    async def _fail_silently(self):
        self.last_update_success = False

    with patch.object(
        GeneracDataUpdateCoordinator,
        "async_config_entry_first_refresh",
        _fail_silently,
    ), pytest.raises(ConfigEntryNotReady) as exc_info:
        await async_setup_entry(hass, config_entry)
    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "initial_refresh_failed"
    assert exc_info.value.translation_placeholders is None

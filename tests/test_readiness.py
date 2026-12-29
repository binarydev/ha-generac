"""Tests for Generac readiness tracking, persistence, and reload-free updates."""
import asyncio
from unittest.mock import AsyncMock
from unittest.mock import patch

from custom_components.generac.auth import DPoPKey
from custom_components.generac.const import CONF_DPOP_PEM
from custom_components.generac.const import CONF_EXERCISE_INTERVAL_DAYS
from custom_components.generac.const import CONF_REFRESH_TOKEN
from custom_components.generac.const import CONF_SERVICE_INTERVAL_HOURS
from custom_components.generac.const import CONF_USERNAME
from custom_components.generac.const import DEVICE_TYPE_GENERATOR
from custom_components.generac.const import DEVICE_TYPE_PROPANE_MONITOR
from custom_components.generac.const import DOMAIN
from custom_components.generac.models import Apparatus
from custom_components.generac.models import ApparatusDetail
from custom_components.generac.models import Item
from custom_components.generac.readiness import ReadinessTracker
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry

_DAY = 86400


def _gen(
    status: int = 1,
    run_time: float | None = 100.0,
    exercise_minutes: float | str | None = None,
) -> Item:
    props = []
    if run_time is not None:
        props.append(
            ApparatusDetail.Property(name="Run Hours", value=run_time, type=71)
        )
    if exercise_minutes is not None:
        props.append(
            ApparatusDetail.Property(
                name="Exercise Duration", value=exercise_minutes, type=95
            )
        )
    return Item(
        apparatus=Apparatus(apparatusId=1, name="Gen", type=DEVICE_TYPE_GENERATOR),
        apparatusDetail=ApparatusDetail(
            apparatusId=1,
            name="Gen",
            apparatusStatus=status,
            properties=props,
        ),
    )


async def test_first_sight_prevents_day_1_alarms_and_ignores_propane(
    hass: HomeAssistant,
) -> None:
    """First sight sets service_baseline_hours = run_time and ignores propane tanks."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="r_entry_1",
        options={CONF_SERVICE_INTERVAL_HOURS: 100, CONF_EXERCISE_INTERVAL_DAYS: 16},
    )
    entry.add_to_hass(hass)
    tracker = ReadinessTracker(hass, entry)
    t0 = 1_700_000_000.0

    propane = Item(
        apparatus=Apparatus(
            apparatusId=2, name="Tank", type=DEVICE_TYPE_PROPANE_MONITOR
        ),
        apparatusDetail=ApparatusDetail(apparatusId=2),
    )
    await tracker.async_update_from_items(
        {"1": _gen(run_time=250.0), "2": propane}, now=t0
    )

    state = tracker.get_device_state("1")
    assert state == {
        "last_exercise_ts": t0,
        "last_run_time": 250.0,
        "last_exercise_minutes": None,
        "service_baseline_hours": 250.0,
    }
    assert tracker.get_device_state("2") is None
    assert tracker.hours_since_service("1") == 0.0
    assert tracker.hours_until_service("1") == 100.0
    assert tracker.is_missed_exercise("1", now=t0) is False


async def test_exercise_detection_via_status_and_run_time_delta(
    hass: HomeAssistant,
) -> None:
    """Detects exercises both during Running/Exercising polls and via run_time delta."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="r_entry_2",
        options={CONF_EXERCISE_INTERVAL_DAYS: 16},
    )
    entry.add_to_hass(hass)
    tracker = ReadinessTracker(hass, entry)
    t0 = 1_700_000_000.0

    await tracker.async_update_from_items({"1": _gen(status=1, run_time=10.0)}, now=t0)

    # 10 days later: active Exercising status (3) updates last_exercise_ts even before run_time increments
    t1 = t0 + 10 * _DAY
    await tracker.async_update_from_items({"1": _gen(status=3, run_time=10.0)}, now=t1)
    assert tracker.get_device_state("1")["last_exercise_ts"] == t1

    # 10 more days later: short 10-min exercise finished between 15-min polls (status back to 1, run_time 10.0 -> 10.2)
    t2 = t1 + 10 * _DAY
    await tracker.async_update_from_items({"1": _gen(status=1, run_time=10.2)}, now=t2)
    assert tracker.get_device_state("1")["last_exercise_ts"] == t2
    assert tracker.is_missed_exercise("1", now=t2) is False

    # Transient None run_time preserves last_run_time
    await tracker.async_update_from_items(
        {"1": _gen(status=1, run_time=None)}, now=t2 + 900
    )
    assert tracker.get_device_state("1")["last_run_time"] == 10.2

    # 17 days after t2 without activity -> missed exercise
    assert tracker.is_missed_exercise("1", now=t2 + 17 * _DAY) is True


async def test_store_persistence_across_restarts_without_mutating_entry_data(
    hass: HomeAssistant,
) -> None:
    """Readiness state persists in HA Store across restarts and never modifies entry.data."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="persist_entry",
        unique_id="user@example.com",
        data={
            CONF_USERNAME: "user@example.com",
            CONF_REFRESH_TOKEN: "rt",
            CONF_DPOP_PEM: DPoPKey.generate().to_pem_str(),
        },
        options={CONF_SERVICE_INTERVAL_HOURS: 100},
    )
    entry.add_to_hass(hass)
    initial_entry_data = dict(entry.data)

    tracker1 = ReadinessTracker(hass, entry)
    t0 = 1_700_000_000.0
    await tracker1.async_update_from_items(
        {"1": _gen(run_time=100.0, exercise_minutes=60)}, now=t0
    )
    await tracker1.async_update_from_items(
        {"1": _gen(run_time=120.0, exercise_minutes=65)}, now=t0 + 3600
    )
    assert dict(entry.data) == initial_entry_data

    # New tracker instance loads persisted baseline and exercise timestamp from Store
    tracker2 = ReadinessTracker(hass, entry)
    await tracker2.async_load()
    assert tracker2.get_device_state("1") == {
        "last_exercise_ts": t0 + 3600,
        "last_run_time": 120.0,
        "last_exercise_minutes": 65.0,
        "service_baseline_hours": 100.0,
    }
    assert tracker2.hours_since_service("1") == 20.0
    assert tracker2.hours_until_service("1") == 80.0


async def test_coordinator_poll_persists_readiness_without_reloading_entry(
    hass: HomeAssistant,
) -> None:
    """Full coordinator poll updates readiness store without triggering ConfigEntry reload."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="coord_persist",
        unique_id="user@example.com",
        data={
            CONF_USERNAME: "user@example.com",
            CONF_REFRESH_TOKEN: "rt",
            CONF_DPOP_PEM: DPoPKey.generate().to_pem_str(),
        },
    )
    entry.add_to_hass(hass)

    poll1 = {"1": _gen(run_time=50.0)}
    poll2 = {"1": _gen(run_time=65.0)}
    with patch(
        "custom_components.generac.api.GeneracApiClient.async_get_data",
        AsyncMock(side_effect=[poll1, poll2]),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        coordinator = hass.data[DOMAIN][entry.entry_id]
        with patch.object(
            hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
        ) as mock_reload:
            await coordinator.async_refresh()
            await hass.async_block_till_done()
            mock_reload.assert_not_called()

        assert coordinator.hours_since_service("1") == 15.0
        assert coordinator.hours_until_service("1") == 85.0

    # Removing the entry cleans up Repairs issues too
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert ir.async_get(hass).issues == {}


async def test_readiness_edge_cases_and_disabled_interval(hass: HomeAssistant) -> None:
    """Edge cases: unknown device, disabled service interval, reset unseen device, NaN/bool values."""
    from custom_components.generac.readiness import readiness_store_key
    from custom_components.generac.utils import safe_float
    from homeassistant.helpers.storage import Store

    assert safe_float(True, "bool") is None
    assert safe_float("nan", "nan") is None
    assert safe_float("inf", "inf") is None

    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="edge_entry",
        options={CONF_SERVICE_INTERVAL_HOURS: 0, CONF_EXERCISE_INTERVAL_DAYS: 0},
    )
    entry.add_to_hass(hass)

    # Pre-seed Store with partially corrupted entries to verify defensive loading
    await Store(hass, 1, readiness_store_key(entry.entry_id)).async_save(
        {
            "devices": {
                "bad_type": "not-a-dict",
                "missing_ts": {"last_run_time": 10.0},
                "valid": {
                    "last_exercise_ts": 1_700_000_000.0,
                    "last_run_time": 42.0,
                    "service_baseline_hours": 30.0,
                },
            }
        }
    )

    tracker = ReadinessTracker(hass, entry)
    await tracker.async_load()
    assert tracker.get_device_state("bad_type") is None
    assert tracker.get_device_state("missing_ts") is None
    assert tracker.hours_since_service("valid") == 12.0
    # Service interval 0 disables hours_until_service
    assert tracker.hours_until_service("valid") is None
    # Exercise interval 0 disables missed exercise
    assert tracker.is_missed_exercise("valid", now=1_800_000_000.0) is False
    # Unknown device returns None / False safely
    assert tracker.hours_since_service("unknown") is None
    assert tracker.days_since_exercise("unknown") is None
    assert tracker.is_missed_exercise("unknown") is False

    # Resetting an unseen device initializes its record cleanly
    await tracker.async_reset_service_timer(
        "new_gen", current_run_time=15.0, now=1_700_000_100.0
    )
    assert tracker.hours_since_service("new_gen") == 0.0


async def test_readiness_missing_initial_runtime_transient_zero_and_concurrent_load(
    hass: HomeAssistant,
) -> None:
    """Verify baseline waits for valid run_time, ignores 0-dips, locks load, and tolerates bad options."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="hardening_entry",
        options={CONF_SERVICE_INTERVAL_HOURS: None, CONF_EXERCISE_INTERVAL_DAYS: "bad"},
    )
    entry.add_to_hass(hass)
    tracker = ReadinessTracker(hass, entry)
    t0 = 1_700_000_000.0

    # 1. First poll lacks run_time (None): baseline stays None so poll 2 does not false-alarm
    await tracker.async_update_from_items({"1": _gen(status=1, run_time=None)}, now=t0)
    assert tracker.get_device_state("1")["service_baseline_hours"] is None
    assert tracker.hours_since_service("1") is None
    assert tracker.hours_until_service("1") is None

    await tracker.async_update_from_items(
        {"1": _gen(status=1, run_time=500.0)}, now=t0 + 900
    )
    assert tracker.get_device_state("1")["service_baseline_hours"] == 500.0
    assert tracker.hours_since_service("1") == 0.0
    # Malformed None/str options fall back safely to defaults (100 h / 16 days)
    assert tracker.hours_until_service("1") == 100.0
    assert tracker.is_missed_exercise("1", now=t0 + 900) is False

    # 2. Transient 0.0 runtime dip (500.0 -> 0.0 -> 500.0) must not drop last_run_time
    # or falsely advance last_exercise_ts.
    await tracker.async_update_from_items(
        {"1": _gen(status=1, run_time=0.0)}, now=t0 + 1800
    )
    assert tracker.get_device_state("1")["last_run_time"] == 500.0
    await tracker.async_update_from_items(
        {"1": _gen(status=1, run_time=500.0)}, now=t0 + 2700
    )
    assert tracker.get_device_state("1")["last_run_time"] == 500.0
    assert tracker.get_device_state("1")["last_exercise_ts"] == t0

    # Resetting the maintenance timer during a transient 0.0 dip keeps 500.0 baseline
    await tracker.async_reset_service_timer("1", current_run_time=0.0, now=t0 + 3000)
    assert tracker.get_device_state("1")["last_run_time"] == 500.0
    assert tracker.get_device_state("1")["service_baseline_hours"] == 500.0
    assert tracker.hours_since_service("1") == 0.0

    # 3. Concurrent async_load calls wait on the load lock, load once, and heal beta stores
    from custom_components.generac.readiness import readiness_store_key
    from homeassistant.helpers.storage import Store

    concurrent_entry = MockConfigEntry(domain=DOMAIN, entry_id="concurrent_entry")
    concurrent_entry.add_to_hass(hass)
    await Store(hass, 1, readiness_store_key(concurrent_entry.entry_id)).async_save(
        {
            "devices": {
                "1": {
                    "last_exercise_ts": t0,
                    "last_run_time": 42.0,
                    "service_baseline_hours": 30.0,
                },
                "beta_uninit": {
                    "last_exercise_ts": t0,
                    "last_run_time": None,
                    "service_baseline_hours": 0.0,
                },
            }
        }
    )

    tracker_conc = ReadinessTracker(hass, concurrent_entry)
    orig_load = tracker_conc._store.async_load

    async def slow_load():
        await asyncio.sleep(0.01)
        return await orig_load()

    with patch.object(
        tracker_conc._store, "async_load", side_effect=slow_load
    ) as mock_load:
        await asyncio.gather(tracker_conc.async_load(), tracker_conc.async_load())

    mock_load.assert_awaited_once()
    assert tracker_conc.hours_since_service("1") == 12.0
    assert (
        tracker_conc.get_device_state("beta_uninit")["service_baseline_hours"] is None
    )


async def test_exercise_detection_via_property_95_quiet_test(
    hass: HomeAssistant,
) -> None:
    """5-minute quiet test incrementing property 95 updates last_exercise_ts with flat run_time."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="quiet_test_entry",
        options={CONF_SERVICE_INTERVAL_HOURS: 100, CONF_EXERCISE_INTERVAL_DAYS: 16},
    )
    entry.add_to_hass(hass)
    tracker = ReadinessTracker(hass, entry)
    t0 = 1_700_000_000.0

    # Baseline: Ready, 9.0 h run_time, 60 exercise minutes
    await tracker.async_update_from_items(
        {"1": _gen(status=1, run_time=9.0, exercise_minutes="60")}, now=t0
    )
    assert tracker.get_device_state("1")["last_exercise_minutes"] == 60.0
    assert tracker.get_device_state("1")["last_exercise_ts"] == t0

    # Day 14: 5-min quiet test finishes between 15-min polls; status=Ready, run_time stays 9.0, prop 95 -> 65
    t14 = t0 + 14 * _DAY
    await tracker.async_update_from_items(
        {"1": _gen(status=1, run_time=9.0, exercise_minutes="65")}, now=t14
    )
    assert tracker.get_device_state("1")["last_exercise_ts"] == t14
    assert tracker.get_device_state("1")["last_exercise_minutes"] == 65.0
    assert tracker.hours_since_service("1") == 0.0

    # Day 16.5 (2.5 days after quiet test): must NOT trigger false missed-exercise alert
    t16_5 = t0 + 16.5 * _DAY
    await tracker.async_update_from_items(
        {"1": _gen(status=1, run_time=9.0, exercise_minutes="65")}, now=t16_5
    )
    assert tracker.is_missed_exercise("1", now=t16_5) is False

    # Day 31 (17 days after t14 with no further increase): missed-exercise turns True
    t31 = t14 + 17 * _DAY
    assert tracker.is_missed_exercise("1", now=t31) is True

    # Restart persistence: fresh tracker loads last_exercise_minutes=65.0 from Store,
    # and detects an exercise that occurred during HA downtime (65 -> 70) on first poll
    tracker2 = ReadinessTracker(hass, entry)
    await tracker2.async_load()
    assert tracker2.get_device_state("1")["last_exercise_minutes"] == 65.0
    await tracker2.async_update_from_items(
        {"1": _gen(status=1, run_time=9.0, exercise_minutes=70)}, now=t31 + 900
    )
    assert tracker2.get_device_state("1")["last_exercise_ts"] == t31 + 900
    assert tracker2.get_device_state("1")["last_exercise_minutes"] == 70.0
    assert tracker2.is_missed_exercise("1", now=t31 + 900) is False


async def test_exercise_minutes_upgrade_baseline_and_reset_edge_cases(
    hass: HomeAssistant,
) -> None:
    """Verify legacy v1 upgrade, 0 baseline, malformed/negative values, zero dips, resets, and propane."""
    from custom_components.generac.readiness import readiness_store_key
    from homeassistant.helpers.storage import Store

    t0 = 1_700_000_000.0
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="prop95_edge_entry",
        options={CONF_EXERCISE_INTERVAL_DAYS: 16},
    )
    entry.add_to_hass(hass)

    # 1. Legacy v1 Store without last_exercise_minutes + corrupt persisted negative value
    await Store(hass, 1, readiness_store_key(entry.entry_id)).async_save(
        {
            "devices": {
                "1": {
                    "last_exercise_ts": t0,
                    "last_run_time": 9.0,
                    "service_baseline_hours": 9.0,
                },
                "neg_persisted": {
                    "last_exercise_ts": t0,
                    "last_run_time": 9.0,
                    "last_exercise_minutes": -10,
                    "service_baseline_hours": 9.0,
                },
            }
        }
    )

    tracker = ReadinessTracker(hass, entry)
    await tracker.async_load()
    assert tracker.get_device_state("1")["last_exercise_minutes"] is None
    assert tracker.get_device_state("neg_persisted")["last_exercise_minutes"] is None

    # First poll after upgrade at t0 + 17 days silently captures baseline (60) without clearing overdue alert
    t17 = t0 + 17 * _DAY
    await tracker.async_update_from_items(
        {"1": _gen(status=1, run_time=9.0, exercise_minutes=60)}, now=t17
    )
    assert tracker.get_device_state("1")["last_exercise_minutes"] == 60.0
    assert tracker.get_device_state("1")["last_exercise_ts"] == t0
    assert tracker.is_missed_exercise("1", now=t17) is True

    # Next poll with increment (60 -> 65) updates last_exercise_ts and clears missed_exercise
    t_ex = t17 + 900
    await tracker.async_update_from_items(
        {"1": _gen(status=1, run_time=9.0, exercise_minutes=65)}, now=t_ex
    )
    assert tracker.get_device_state("1")["last_exercise_ts"] == t_ex
    assert tracker.get_device_state("1")["last_exercise_minutes"] == 65.0
    assert tracker.is_missed_exercise("1", now=t_ex) is False

    # 2. Brand-new generator starting at explicit 0 detects first 5-min exercise (0 -> 5)
    await tracker.async_update_from_items(
        {"brand_new": _gen(status=1, run_time=0.0, exercise_minutes=0)}, now=t_ex
    )
    assert tracker.get_device_state("brand_new")["last_exercise_minutes"] == 0.0
    await tracker.async_update_from_items(
        {"brand_new": _gen(status=1, run_time=0.0, exercise_minutes=5)},
        now=t_ex + 900,
    )
    assert tracker.get_device_state("brand_new")["last_exercise_ts"] == t_ex + 900
    assert tracker.get_device_state("brand_new")["last_exercise_minutes"] == 5.0

    # 3. Transient None, non-numeric, negative, and bool values preserve 65.0 and never false-trigger
    for idx, bad_val in enumerate((None, "bad", -5, True), start=1):
        await tracker.async_update_from_items(
            {"1": _gen(status=1, run_time=9.0, exercise_minutes=bad_val)},
            now=t_ex + idx * 900,
        )
        assert tracker.get_device_state("1")["last_exercise_minutes"] == 65.0
        assert tracker.get_device_state("1")["last_exercise_ts"] == t_ex

    await tracker.async_update_from_items(
        {"1": _gen(status=1, run_time=9.0, exercise_minutes=65)}, now=t_ex + 5000
    )
    assert tracker.get_device_state("1")["last_exercise_minutes"] == 65.0
    assert tracker.get_device_state("1")["last_exercise_ts"] == t_ex

    # 4. Transient zero dip (65 -> 0 -> 65) does not drop baseline or falsely advance last_exercise_ts
    await tracker.async_update_from_items(
        {"1": _gen(status=1, run_time=9.0, exercise_minutes=0)}, now=t_ex + 6000
    )
    assert tracker.get_device_state("1")["last_exercise_minutes"] == 65.0
    assert tracker.get_device_state("1")["last_exercise_ts"] == t_ex
    await tracker.async_update_from_items(
        {"1": _gen(status=1, run_time=9.0, exercise_minutes=65)}, now=t_ex + 7000
    )
    assert tracker.get_device_state("1")["last_exercise_minutes"] == 65.0
    assert tracker.get_device_state("1")["last_exercise_ts"] == t_ex

    # 5. Non-zero reset (65 -> 5 -> 10) re-baselines to 5 without firing, then detects 5 -> 10
    await tracker.async_update_from_items(
        {"1": _gen(status=1, run_time=9.0, exercise_minutes=5)}, now=t_ex + 8000
    )
    assert tracker.get_device_state("1")["last_exercise_minutes"] == 5.0
    assert tracker.get_device_state("1")["last_exercise_ts"] == t_ex
    await tracker.async_update_from_items(
        {"1": _gen(status=1, run_time=9.0, exercise_minutes=10)}, now=t_ex + 9000
    )
    assert tracker.get_device_state("1")["last_exercise_minutes"] == 10.0
    assert tracker.get_device_state("1")["last_exercise_ts"] == t_ex + 9000

    # 6. Propane monitor carrying property 95 is ignored
    propane_with_95 = Item(
        apparatus=Apparatus(
            apparatusId=2, name="Tank", type=DEVICE_TYPE_PROPANE_MONITOR
        ),
        apparatusDetail=ApparatusDetail(
            apparatusId=2,
            properties=[
                ApparatusDetail.Property(name="Exercise Duration", value="15", type=95)
            ],
        ),
    )
    await tracker.async_update_from_items({"2": propane_with_95}, now=t_ex + 9500)
    assert tracker.get_device_state("2") is None

    # 7. async_reset_service_timer preserves last_exercise_minutes on existing device
    # and initializes last_exercise_minutes=None on an unseen device
    await tracker.async_reset_service_timer("1", current_run_time=9.0, now=t_ex + 10000)
    assert tracker.get_device_state("1")["last_exercise_minutes"] == 10.0
    await tracker.async_reset_service_timer(
        "unseen_gen", current_run_time=20.0, now=t_ex + 10100
    )
    assert tracker.get_device_state("unseen_gen") == {
        "last_exercise_ts": t_ex + 10100,
        "last_run_time": 20.0,
        "last_exercise_minutes": None,
        "service_baseline_hours": 20.0,
    }


async def test_days_since_and_is_missed_exercise_missing_record_and_timestamp(
    hass: HomeAssistant,
) -> None:
    """Missing device records and None last_exercise_ts return None / False safely."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="missing_ts_entry",
        options={CONF_EXERCISE_INTERVAL_DAYS: 16},
    )
    entry.add_to_hass(hass)
    tracker = ReadinessTracker(hass, entry)
    await tracker.async_load()

    # Unknown device with active exercise_interval_days (> 0)
    assert tracker.is_missed_exercise("unknown", now=1_700_000_000.0) is False

    # Persisted/in-memory record lacking last_exercise_ts
    tracker._devices["no_ts"] = {
        "last_exercise_ts": None,
        "last_run_time": 10.0,
        "last_exercise_minutes": None,
        "service_baseline_hours": 10.0,
    }
    assert tracker.days_since_exercise("no_ts", now=1_700_000_000.0) is None
    assert tracker.is_missed_exercise("no_ts", now=1_700_000_000.0) is False

    # Non-Item values are skipped and entries without a string entry_id skip Store I/O
    await tracker.async_update_from_items({"bad": "not-an-item"}, now=1_700_000_000.0)
    assert tracker.get_device_state("bad") is None

    from types import SimpleNamespace

    ephemeral_tracker = ReadinessTracker(hass, SimpleNamespace(entry_id=None))
    await ephemeral_tracker.async_update_from_items(
        {"1": _gen(run_time=12.0)}, now=1_700_000_000.0
    )
    assert ephemeral_tracker.get_device_state("1")["last_run_time"] == 12.0

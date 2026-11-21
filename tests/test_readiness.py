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
        "last_outage_ts": None,
        "last_observed_exercise_ts": None,
        "last_outage_duration_minutes": None,
        "last_outage_details": None,
        "active_session": None,
        "fault_active": False,
    }
    assert tracker.get_device_state("2") is None
    assert tracker.hours_since_service("1") == 0.0
    assert tracker.hours_until_service("1") == 100.0
    assert tracker.is_missed_exercise("1", now=t0) is False
    assert tracker.last_outage("1") is None
    assert tracker.last_exercise("1") is None
    assert tracker.last_outage_duration_minutes("1") is None
    assert tracker.last_outage_details("1") is None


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

    # New tracker instance loads persisted baseline, outage ledger, and exercise timestamp
    tracker2 = ReadinessTracker(hass, entry)
    await tracker2.async_load()
    assert tracker2.get_device_state("1") == {
        "last_exercise_ts": t0 + 3600,
        "last_run_time": 120.0,
        "last_exercise_minutes": 65.0,
        "service_baseline_hours": 100.0,
        "last_outage_ts": t0 + 3600,
        "last_observed_exercise_ts": None,
        "last_outage_duration_minutes": 1200.0,
        "last_outage_details": {
            "started_at": (t0 + 3600) - 20.0 * 3600.0,
            "ended_at": t0 + 3600,
            "run_hours_delta": 20.0,
            "estimated_fuel_used": 44.0,
            "inferred": True,
        },
        "active_session": None,
        "fault_active": False,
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
    """5-minute quiet test incrementing property 95 updates last_exercise_ts and emits event."""
    from custom_components.generac.const import EVENT_EXERCISE_COMPLETED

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
    ev = await tracker.async_update_from_items(
        {"1": _gen(status=1, run_time=9.0, exercise_minutes="65")}, now=t14
    )
    assert [e[0] for e in ev["1"]] == [EVENT_EXERCISE_COMPLETED]
    assert ev["1"][0][1] == {"duration_minutes": 5.0, "inferred": True}
    assert tracker.last_exercise("1").timestamp() == t14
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
    gen_with_voltage = _gen(status=1, run_time=9.0, exercise_minutes=70)
    gen_with_voltage.apparatusDetail.properties.append(
        ApparatusDetail.Property(name="Battery Voltage", value=13.2, type=70)
    )
    ev2 = await tracker2.async_update_from_items({"1": gen_with_voltage}, now=t31 + 900)
    assert [e[0] for e in ev2["1"]] == [EVENT_EXERCISE_COMPLETED]
    assert ev2["1"][0][1] == {
        "duration_minutes": 5.0,
        "inferred": True,
        "battery_voltage": 13.2,
    }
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
        "last_outage_ts": None,
        "last_observed_exercise_ts": None,
        "last_outage_duration_minutes": None,
        "last_outage_details": None,
        "active_session": None,
        "fault_active": False,
    }


async def test_v1_to_v2_migration_and_session_classification(
    hass: HomeAssistant,
) -> None:
    """v1 store migrates cleanly and unobserved run_time deltas classify accurately."""
    from custom_components.generac.const import CONF_FUEL_BURN_RATE
    from custom_components.generac.const import EVENT_EXERCISE_COMPLETED
    from custom_components.generac.const import EVENT_FAULT_CLEARED
    from custom_components.generac.const import EVENT_FAULT_DETECTED
    from custom_components.generac.const import EVENT_OUTAGE_ENDED
    from custom_components.generac.const import EVENT_OUTAGE_STARTED
    from custom_components.generac.readiness import readiness_store_key
    from homeassistant.helpers.storage import Store

    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="v1_migrate_entry",
        options={CONF_FUEL_BURN_RATE: 3.0},
    )
    entry.add_to_hass(hass)
    t0 = 1_700_000_000.0

    # Seed both a v0.6.0 v1 record (missing last_exercise_minutes) and a v0.6.2 v1
    # record (carrying last_exercise_minutes) with no session ledger fields yet.
    await Store(hass, 1, readiness_store_key(entry.entry_id)).async_save(
        {
            "devices": {
                "1": {
                    "last_exercise_ts": t0,
                    "last_run_time": 100.0,
                    "service_baseline_hours": 80.0,
                },
                "v062": {
                    "last_exercise_ts": t0,
                    "last_run_time": 100.0,
                    "last_exercise_minutes": 60.0,
                    "service_baseline_hours": 80.0,
                },
            }
        }
    )

    tracker = ReadinessTracker(hass, entry)
    await tracker.async_load()
    assert tracker.get_device_state("1")["last_exercise_minutes"] is None
    assert tracker.get_device_state("v062")["last_exercise_minutes"] == 60.0
    assert tracker.hours_since_service("1") == 20.0
    assert tracker.last_outage("1") is None
    assert tracker.last_exercise("1") is None
    assert tracker.last_outage_duration_minutes("1") is None

    # 1. Short unobserved run_time jump (+0.2 h = 12 min <= 21 min default) -> exercise
    ev1 = await tracker.async_update_from_items(
        {"1": _gen(status=1, run_time=100.2)}, now=t0 + 900
    )
    assert [e[0] for e in ev1["1"]] == [EVENT_EXERCISE_COMPLETED]
    assert ev1["1"][0][1]["inferred"] is True
    assert tracker.last_exercise("1").timestamp() == t0 + 900
    assert tracker.last_outage("1") is None

    # 2. Custom single-cycle exercise_minutes (30 min -> 35 min threshold):
    #    +0.5 h (30 min) classifies as exercise.
    gen_30m = _gen(status=1, run_time=100.7)
    gen_30m.apparatusDetail.properties.append(
        ApparatusDetail.Property(name="Exercise Minutes", value="30", type=95)
    )
    ev2 = await tracker.async_update_from_items({"1": gen_30m}, now=t0 + 3600)
    assert [e[0] for e in ev2["1"]] == [EVENT_EXERCISE_COMPLETED]
    assert tracker.last_outage("1") is None

    # 3. Bogus cumulative exercise_minutes (1635 > 60) falls back to 21 min threshold:
    #    +0.5 h (30 min) classifies as an inferred outage (0.5 h * 3.0 gal/h = 1.5 gal).
    gen_bogus_ex = _gen(status=1, run_time=101.2)
    gen_bogus_ex.apparatusDetail.properties.append(
        ApparatusDetail.Property(name="Exercise Minutes", value="1635", type=95)
    )
    ev3 = await tracker.async_update_from_items({"1": gen_bogus_ex}, now=t0 + 7200)
    assert [e[0] for e in ev3["1"]] == [EVENT_OUTAGE_ENDED]
    assert ev3["1"][0][1]["inferred"] is True
    assert ev3["1"][0][1]["estimated_fuel_used"] == 1.5
    assert tracker.last_outage_duration_minutes("1") == 30.0
    details = tracker.last_outage_details("1")
    assert details["inferred"] is True
    assert details["run_hours_delta"] == 0.5
    assert details["estimated_fuel_used"] == 1.5
    assert "started_at" in details and "ended_at" in details

    # 4. Observed outage start -> fault detected -> restart -> fault cleared -> outage ended
    ev4 = await tracker.async_update_from_items(
        {"1": _gen(status=2, run_time=101.2)}, now=t0 + 10000
    )
    assert [e[0] for e in ev4["1"]] == [EVENT_OUTAGE_STARTED]

    fault_gen = _gen(status=2, run_time=101.5)
    fault_gen.apparatusDetail.showWarning = True
    fault_gen.apparatusDetail.eCodeLabel = "E2800"
    ev5 = await tracker.async_update_from_items({"1": fault_gen}, now=t0 + 10900)
    assert [e[0] for e in ev5["1"]] == [EVENT_FAULT_DETECTED]

    # Reload tracker from v2 store: still in fault & active outage -> no duplicate start/fault
    tracker2 = ReadinessTracker(hass, entry)
    ev6 = await tracker2.async_update_from_items({"1": fault_gen}, now=t0 + 11200)
    assert ev6 == {}

    # Clear fault and end outage
    ev7 = await tracker2.async_update_from_items(
        {"1": _gen(status=1, run_time=102.2)}, now=t0 + 13600
    )
    assert [e[0] for e in ev7["1"]] == [EVENT_OUTAGE_ENDED, EVENT_FAULT_CLEARED]
    assert tracker2.last_outage_duration_minutes("1") == 60.0
    assert tracker2.last_outage_details("1")["estimated_fuel_used"] == 3.0


async def test_run_log_codes_do_not_trigger_fault_events(
    hass: HomeAssistant,
) -> None:
    """Run-log codes 42/46 never trigger faults and are stripped from fault payloads."""
    from custom_components.generac.const import EVENT_EXERCISE_STARTED
    from custom_components.generac.const import EVENT_FAULT_CLEARED
    from custom_components.generac.const import EVENT_FAULT_DETECTED

    entry = MockConfigEntry(domain=DOMAIN, entry_id="run_log_fault_entry")
    entry.add_to_hass(hass)
    tracker = ReadinessTracker(hass, entry)
    t0 = 1_700_000_000.0

    await tracker.async_update_from_items({"1": _gen(status=1, run_time=10.0)}, now=t0)

    ready_42 = _gen(status=1, run_time=10.0)
    ready_42.apparatusDetail.eCodeLabel = "42"
    ev_ready = await tracker.async_update_from_items({"1": ready_42}, now=t0 + 600)
    assert ev_ready == {}
    assert tracker.get_device_state("1")["fault_active"] is False

    ex_46 = _gen(status=3, run_time=10.0)
    ex_46.apparatusDetail.eCodeLabel = "46"
    ev_ex = await tracker.async_update_from_items({"1": ex_46}, now=t0 + 1200)
    assert [e[0] for e in ev_ex["1"]] == [EVENT_EXERCISE_STARTED]
    assert tracker.get_device_state("1")["fault_active"] is False

    # status=4 triggers fault_detected, but run-log code "42" is stripped from payload
    warn_42 = _gen(status=4, run_time=10.0)
    warn_42.apparatusDetail.eCodeLabel = "42"
    ev_warn = await tracker.async_update_from_items({"1": warn_42}, now=t0 + 1800)
    assert EVENT_FAULT_DETECTED in [e[0] for e in ev_warn["1"]]
    fault_payload = dict(ev_warn["1"])[EVENT_FAULT_DETECTED]
    assert "error_code" not in fault_payload
    assert tracker.get_device_state("1")["fault_active"] is True

    clear_gen = _gen(status=1, run_time=10.0)
    clear_gen.apparatusDetail.statusText = "Ready to run"
    ev_clear = await tracker.async_update_from_items({"1": clear_gen}, now=t0 + 2400)
    assert [e[0] for e in ev_clear["1"]] == [EVENT_FAULT_CLEARED]
    assert dict(ev_clear["1"])[EVENT_FAULT_CLEARED]["status_text"] == "Ready to run"
    assert tracker.get_device_state("1")["fault_active"] is False


async def test_session_ledger_defensive_edge_cases(hass: HomeAssistant) -> None:
    """Cover burn-rate fallback, malformed session metadata, zero-wall fallback, and unknown devices."""
    from custom_components.generac.const import CONF_FUEL_BURN_RATE
    from custom_components.generac.const import DEFAULT_FUEL_BURN_RATE
    from custom_components.generac.readiness import _fuel_burn_rate
    from custom_components.generac.readiness import _sanitize_active_session
    from custom_components.generac.readiness import _sanitize_outage_details

    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id="ledger_edge_entry",
        options={CONF_FUEL_BURN_RATE: 0},
    )
    entry.add_to_hass(hass)
    assert _fuel_burn_rate(entry) == DEFAULT_FUEL_BURN_RATE
    assert _sanitize_active_session({"kind": "invalid", "started_at": 1.0}) is None
    assert _sanitize_active_session({"kind": "outage", "started_at": None}) is None
    assert _sanitize_outage_details({"started_at": 1.0, "ended_at": None}) is None

    tracker = ReadinessTracker(hass, entry)
    assert tracker.last_outage("missing") is None
    assert tracker.last_exercise("missing") is None
    assert tracker.last_outage_duration_minutes("missing") is None
    assert tracker.last_outage_details("missing") is None
    assert tracker._finalize_active_session({}, 100.0, 10.0, 13.0, 2.2) is None
    bad_record = {"active_session": {"kind": "other", "started_at": 100.0}}
    assert tracker._finalize_active_session(bad_record, 200.0, 10.0, 13.0, 2.2) is None

    t0 = 1_700_000_000.0
    await tracker.async_update_from_items({"1": _gen(status=2, run_time=10.0)}, now=t0)
    ev = await tracker.async_update_from_items(
        {"1": _gen(status=1, run_time=10.5)}, now=t0
    )
    assert ev["1"][0][1]["duration_minutes"] == 30.0
    assert tracker.last_outage_duration_minutes("1") == 30.0

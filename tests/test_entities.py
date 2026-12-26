"""Entity-level tests — run only where Home Assistant is importable.

These exercise the thin adapter layer between the coordinator data and
HA state: the fault-summary severity machine, status-bit binary sensors,
operating-mode enum coercion, and the time-to-* projections.

Strategy: construct the entity with a fake coordinator/device, neutralise
``async_write_ha_state`` (it needs a live HA platform), then drive
``_handle_coordinator_update`` and assert the computed attributes. No HA
event loop or hass fixture required, so it stays fast and version-robust.

CI runners without Home Assistant (the 3.12/3.13 pure matrix) skip this
whole module via ``importorskip``. A separate CI job installs HA to run it.
"""
import pytest

pytest.importorskip("homeassistant")

# Importing the real platform modules (no sys.modules stubs here) also
# acts as a smoke test: it would have caught the missing PI18-enum
# re-export that broke integration load.
from custom_components.dess_monitor_local import binary_sensor as bs  # noqa: E402
from custom_components.dess_monitor_local.sensors import (  # noqa: E402
    direct_energy_sensors as des,
)
from custom_components.dess_monitor_local.sensors import direct_sensor as ds  # noqa: E402


class _Dev:
    inverter_id = "easun_4200"
    name = "easun 4200"
    firmware_version = "0.0.1"


class _Coord:
    """Minimal stand-in for the DataUpdateCoordinator."""
    def __init__(self, data):
        self.data = {"easun_4200": data}

    # CoordinatorEntity registers a listener on add; never called here.
    def async_add_listener(self, *a, **k):
        return lambda: None


def _neutralise_write(entity):
    # async_write_ha_state needs a live platform; replace with a no-op so
    # we can call _handle_coordinator_update synchronously.
    entity.async_write_ha_state = lambda: None
    return entity


def _make(cls, data, *args):
    ent = cls(_Dev(), _Coord(data), *args)
    return _neutralise_write(ent)


# ---------------------------------------------------------------------------
# Smoke: every platform module imports (regression guard for load failures)
# ---------------------------------------------------------------------------
def test_all_platforms_import():
    from custom_components.dess_monitor_local import (  # noqa: F401
        binary_sensor,
        button,
        number,
        select,
        sensor,
        switch,
    )


# ---------------------------------------------------------------------------
# DirectOperatingModeSensor
# ---------------------------------------------------------------------------
class TestOperatingModeSensor:
    def test_enum_instance_coerced_to_name(self):
        from custom_components.dess_monitor_local.api.decoders.enums import OperatingMode
        ent = _make(ds.DirectOperatingModeSensor, {"qmod": {"operating_mode": OperatingMode.Battery}})
        ent._handle_coordinator_update()
        assert ent._attr_native_value == "Battery"

    def test_unknown_string_becomes_none(self):
        ent = _make(ds.DirectOperatingModeSensor, {"qmod": {"operating_mode": "Nonsense"}})
        ent._handle_coordinator_update()
        assert ent._attr_native_value is None

    def test_missing_section(self):
        ent = _make(ds.DirectOperatingModeSensor, {"qmod": {}})
        ent._handle_coordinator_update()
        assert ent._attr_native_value is None


# ---------------------------------------------------------------------------
# DirectInverterFaultSummarySensor — severity machine
# ---------------------------------------------------------------------------
class TestFaultSummary:
    def _make(self, qpiws=None, qfws=None):
        return _make_summary({"qpiws": qpiws or {}, "qfws": qfws or {}})

    def test_ok_when_clear(self):
        ent = self._make(qpiws={"overload": False, "inverter_fault": False})
        ent._handle_coordinator_update()
        assert ent._attr_native_value == "OK"

    def test_single_warning(self):
        ent = self._make(qpiws={"overload": True})
        ent._handle_coordinator_update()
        assert ent._attr_native_value == "Warning: Overload"

    def test_multiple_warnings_shows_count(self):
        ent = self._make(qpiws={"overload": True, "fan_locked": True})
        ent._handle_coordinator_update()
        # Highest severity (fan_locked is above overload) + "+1 more".
        assert "more" in ent._attr_native_value

    def test_pi18_fault_code_takes_priority(self):
        ent = self._make(qfws={"fault_code": 2, "fault_description": "Over temperature"})
        ent._handle_coordinator_update()
        assert ent._attr_native_value == "Fault: Over temperature"

    def test_agent_warn_prefix_recognised(self):
        # Agent uses warn_* naming; the summary must see it via _flag_set.
        ent = self._make(qfws={"warn_pv_low_voltage": True})
        ent._handle_coordinator_update()
        assert ent._attr_native_value.startswith("Warning")

    def test_active_count_attribute(self):
        ent = self._make(qpiws={"overload": True, "fan_locked": True})
        ent._handle_coordinator_update()
        assert ent._attr_extra_state_attributes["active_count"] == 2


def _make_summary(data):
    ent = ds.DirectInverterFaultSummarySensor(_Dev(), _Coord(data))
    return _neutralise_write(ent)


# ---------------------------------------------------------------------------
# Status-bit binary sensors
# ---------------------------------------------------------------------------
class TestStatusBitBinarySensors:
    def _bit(self, raw_field, parser, flag_key, qpigs):
        ent = bs._StatusBitBinarySensor(
            _Dev(), _Coord(qpigs),
            raw_field=raw_field, parser=parser, flag_key=flag_key,
            sensor_suffix=flag_key, name=flag_key, device_class=None,
        )
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        return ent._attr_is_on

    def test_inverter_on_true(self):
        from custom_components.dess_monitor_local.api.decoders.enums import (
            parse_device_status_bits_b7_b0,
        )
        on = self._bit(
            "device_status_bits_b7_b0", parse_device_status_bits_b7_b0,
            "inverter_on", {"qpigs": {"device_status_bits_b7_b0": "00000001"}},
        )
        assert on is True

    def test_fault_false(self):
        from custom_components.dess_monitor_local.api.decoders.enums import (
            parse_device_status_bits_b7_b0,
        )
        on = self._bit(
            "device_status_bits_b7_b0", parse_device_status_bits_b7_b0,
            "fault", {"qpigs": {"device_status_bits_b7_b0": "00000001"}},
        )
        assert on is False

    def test_missing_field_is_none(self):
        from custom_components.dess_monitor_local.api.decoders.enums import (
            parse_device_status_bits_b7_b0,
        )
        on = self._bit(
            "device_status_bits_b7_b0", parse_device_status_bits_b7_b0,
            "fault", {"qpigs": {}},
        )
        assert on is None


class TestAnyWarning:
    def _make(self, data):
        ent = bs._AnyWarningBinarySensor(_Dev(), _Coord(data))
        return _neutralise_write(ent)

    def test_off_when_all_clear(self):
        ent = self._make({"qpiws": {"overload": False}, "qfws": {}})
        ent._handle_coordinator_update()
        assert ent._attr_is_on is False

    def test_on_via_qpiws_bit(self):
        ent = self._make({"qpiws": {"overload": True}, "qfws": {}})
        ent._handle_coordinator_update()
        assert ent._attr_is_on is True

    def test_on_via_pi18_fault_code(self):
        ent = self._make({"qpiws": {}, "qfws": {"fault_code": 5}})
        ent._handle_coordinator_update()
        assert ent._attr_is_on is True

    def test_on_via_agent_warn_flag(self):
        ent = self._make({"qpiws": {}, "qfws": {"warn_overload": True}})
        ent._handle_coordinator_update()
        assert ent._attr_is_on is True


# ---------------------------------------------------------------------------
# Time-to-* sensors (use a stub SoC sensor exposing native_value/capacity_ah)
# ---------------------------------------------------------------------------
class _StubSoc:
    def __init__(self, soc, capacity):
        self.native_value = soc
        self.capacity_ah = capacity


class TestTimeToFull:
    def test_hours_to_full(self):
        soc = _StubSoc(50.0, 100.0)
        ent = ds_energy_time_to_full(soc, qpigs={"battery_charging_current": "10"})
        ent._handle_coordinator_update()
        # (100-50)/100 * 100 Ah / 10 A = 5 h.
        assert ent._attr_native_value == pytest.approx(5.0, abs=0.01)

    def test_none_when_not_charging(self):
        soc = _StubSoc(50.0, 100.0)
        ent = ds_energy_time_to_full(soc, qpigs={"battery_charging_current": "0"})
        ent._handle_coordinator_update()
        assert ent._attr_native_value is None


def ds_energy_time_to_full(soc_sensor, qpigs):
    ent = des.DirectBatteryTimeToFullSensor(_Dev(), _Coord({"qpigs": qpigs}), soc_sensor)
    return _neutralise_write(ent)


# ---------------------------------------------------------------------------
# Domain-model migration (Phase C): metric sensors prefer the typed snapshot
# ---------------------------------------------------------------------------
class _SnapCoord(_Coord):
    """Coordinator stub exposing both legacy data and a snapshot."""

    def __init__(self, data, snapshot):
        super().__init__(data)
        self.snapshots = {"easun_4200": snapshot}


class TestSnapshotMetricMigration:
    def _snap(self, **metric_kwargs):
        from custom_components.dess_monitor_local.api.model import (
            DeviceSnapshot,
            Metrics,
        )
        return DeviceSnapshot(metrics=Metrics(**metric_kwargs))

    def test_snapshot_value_wins_over_legacy(self):
        # Legacy says 99.9, snapshot says 27.3 — the typed snapshot wins.
        snap = self._snap(battery_voltage=27.3)
        ent = ds.DirectBatteryVoltageSensor(
            _Dev(), _SnapCoord({"qpigs": {"battery_voltage": "99.9"}}, snap)
        )
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        assert ent._attr_native_value == 27.3

    def test_fabricated_field_none_goes_unavailable(self):
        # SMG-II: bus_voltage is None in the model (was a fake "400") → None.
        snap = self._snap(bus_voltage=None)
        ent = ds.DirectBusVoltageSensor(
            _Dev(), _SnapCoord({"qpigs": {"bus_voltage": "400"}}, snap)
        )
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        assert ent._attr_native_value is None

    def test_legacy_fallback_when_no_snapshots(self):
        # Coordinator without .snapshots → parse the legacy section.
        ent = ds.DirectBatteryVoltageSensor(
            _Dev(), _Coord({"qpigs": {"battery_voltage": "27.0"}})
        )
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        assert ent._attr_native_value == 27.0

    def test_ratings_numeric_from_snapshot(self):
        from custom_components.dess_monitor_local.api.model import (
            DeviceSnapshot,
            Ratings,
        )
        snap = DeviceSnapshot(ratings=Ratings(output_active_power=4200.0))
        ent = ds.DirectWattSensorBase(
            _Dev(),
            _SnapCoord({"qpiri": {"rated_output_active_power": "9999"}}, snap),
            data_section="qpiri", data_key="rated_output_active_power",
            name_suffix="Rated Output Active Power",
        )
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        assert ent._attr_native_value == 4200.0


class TestSnapshotEnumMigration:
    def test_enum_value_from_snapshot(self):
        from custom_components.dess_monitor_local.api.decoders.enums import (
            OutputSourcePriority,
        )
        from custom_components.dess_monitor_local.api.model import (
            DeviceSnapshot,
            Ratings,
        )
        snap = DeviceSnapshot(
            ratings=Ratings(output_source_priority=OutputSourcePriority.SBU)
        )
        ent = ds.OutputSourcePrioritySensor(
            _Dev(),
            _SnapCoord({"qpiri": {"output_source_priority": "UtilityFirst"}}, snap),
            data_section="qpiri", data_key="output_source_priority",
            name_suffix="Output Source Priority",
        )
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        assert ent._attr_native_value == "SBU"  # snapshot wins over legacy

    def test_enum_none_goes_unavailable(self):
        from custom_components.dess_monitor_local.api.model import (
            DeviceSnapshot,
            Ratings,
        )
        # SMG-II has no battery-type register → None (was fabricated).
        snap = DeviceSnapshot(ratings=Ratings(battery_type=None))
        ent = ds.BatteryTypeSensor(
            _Dev(),
            _SnapCoord({"qpiri": {"battery_type": "UserDefined"}}, snap),
            data_section="qpiri", data_key="battery_type", name_suffix="Battery Type",
        )
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        assert ent._attr_native_value is None

    def test_operating_mode_from_snapshot(self):
        from custom_components.dess_monitor_local.api.decoders.enums import (
            OperatingMode,
        )
        from custom_components.dess_monitor_local.api.model import (
            DeviceSnapshot,
            Metrics,
        )
        snap = DeviceSnapshot(metrics=Metrics(mode=OperatingMode.Battery))
        ent = ds.DirectOperatingModeSensor(_Dev(), _SnapCoord({"qmod": {}}, snap))
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        assert ent._attr_native_value == "Battery"


class TestCapabilityGating:
    """Phase C group 4: structurally-absent sensors aren't created."""

    def test_modbus_drops_fabricated_qpigs(self):
        from custom_components.dess_monitor_local import sensor as sm
        bus = ds.DirectBusVoltageSensor(_Dev(), _Coord({}))
        assert sm._supported(bus, "modbus") is False    # SMG has no bus voltage
        assert sm._supported(bus, "voltronic") is True   # PI30 does

    def test_modbus_keeps_real_field(self):
        from custom_components.dess_monitor_local import sensor as sm
        batv = ds.DirectBatteryVoltageSensor(_Dev(), _Coord({}))
        assert sm._supported(batv, "modbus") is True

    def test_qpiri_fabricated_dropped_real_kept(self):
        from custom_components.dess_monitor_local import sensor as sm
        rated = ds.DirectWattSensorBase(
            _Dev(), _Coord({}), data_section="qpiri",
            data_key="rated_output_active_power", name_suffix="x",
        )
        bulk = ds.DirectVoltageSensorBase(
            _Dev(), _Coord({}), data_section="qpiri",
            data_key="bulk_charging_voltage", name_suffix="x",
        )
        assert sm._supported(rated, "modbus") is False   # fabricated nameplate
        assert sm._supported(bulk, "modbus") is True      # real config value

    def test_non_typed_sensor_not_gated(self):
        from custom_components.dess_monitor_local import sensor as sm
        summary = ds.DirectInverterFaultSummarySensor(_Dev(), _Coord({}))
        assert sm._supported(summary, "modbus") is True


class TestSnapshotDerivedMigration:
    """Phase C group 5: the derived energy / time-to-* sensors read their
    physical inputs (battery currents & voltage, PV / output power) from the
    typed snapshot, falling back to the legacy section when none exists."""

    def _snap(self, **metric_kwargs):
        from custom_components.dess_monitor_local.api.model import (
            DeviceSnapshot,
            Metrics,
        )
        return DeviceSnapshot(metrics=Metrics(**metric_kwargs))

    def test_battery_in_energy_uses_snapshot(self):
        # Signed +5 A charge × 27 V = 135 W fed to the integrator. Legacy
        # qpigs says something else — the snapshot wins.
        snap = self._snap(battery_current=5.0, battery_voltage=27.0)
        ent = des.DirectBatteryInEnergySensor(
            _Dev(),
            _SnapCoord(
                {"qpigs": {"battery_charging_current": "999",
                           "battery_voltage": "99"}},
                snap,
            ),
        )
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        assert ent._prev_power == pytest.approx(135.0)

    def test_battery_out_energy_uses_snapshot(self):
        # Signed −22 A → 22 A discharge × 27 V = 594 W.
        snap = self._snap(battery_current=-22.0, battery_voltage=27.0)
        ent = des.DirectBatteryOutEnergySensor(
            _Dev(),
            _SnapCoord({"qpigs": {"battery_discharge_current": "0",
                                  "battery_voltage": "0"}}, snap),
        )
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        assert ent._prev_power == pytest.approx(594.0)

    def test_battery_in_charge_zero_when_discharging(self):
        # Discharging: derived charge current is 0 → integrator power 0.
        snap = self._snap(battery_current=-10.0, battery_voltage=27.0)
        ent = des.DirectBatteryInEnergySensor(_Dev(), _SnapCoord({}, snap))
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        assert ent._prev_power == 0.0

    def test_time_to_full_reads_charge_from_snapshot(self):
        # SoC 50 %, 100 Ah, +10 A charge from the snapshot → 5 h.
        snap = self._snap(battery_current=10.0, battery_voltage=27.0)
        ent = des.DirectBatteryTimeToFullSensor(
            _Dev(), _SnapCoord({"qpigs": {}}, snap), _StubSoc(50.0, 100.0)
        )
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        assert ent._attr_native_value == pytest.approx(5.0, abs=0.01)

    def test_energy_legacy_fallback_without_snapshot(self):
        # No snapshot → parse the legacy section exactly as before.
        ent = des.DirectBatteryInEnergySensor(
            _Dev(),
            _Coord({"qpigs": {"battery_charging_current": "5",
                              "battery_voltage": "27"}}),
        )
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        assert ent._prev_power == pytest.approx(135.0)

    def test_smg_style_no_bus_but_battery_energy_works(self):
        # SMG-II: bus_voltage None, but real battery fields → energy still
        # accumulates (the no-fabrication goal doesn't break derived sensors).
        snap = self._snap(
            battery_current=-22.0, battery_voltage=27.0, bus_voltage=None,
        )
        ent = des.DirectBatteryOutEnergySensor(_Dev(), _SnapCoord({}, snap))
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        assert ent._prev_power == pytest.approx(594.0)


class TestPI18ExtrasMigration:
    """Phase C group 5b: the PI18-only sensors (PV2, MPPT temps, direction /
    status enums — all folded into qpigs) read from the typed snapshot."""

    def test_pv2_voltage_from_snapshot(self):
        from custom_components.dess_monitor_local.api.model import (
            DeviceSnapshot,
            Metrics,
            PvInput,
        )
        snap = DeviceSnapshot(metrics=Metrics(pv2=PvInput(voltage=120.5)))
        ent = ds.DirectPV2InputVoltageSensor(
            _Dev(), _SnapCoord({"qpigs": {"pv2_input_voltage": "0.0"}}, snap)
        )
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        assert ent._attr_native_value == 120.5

    def test_pv2_none_goes_unavailable(self):
        from custom_components.dess_monitor_local.api.model import (
            DeviceSnapshot,
            Metrics,
        )
        # Single-MPPT device: pv2 is None → the PV2 sensor reports nothing.
        snap = DeviceSnapshot(metrics=Metrics(pv2=None))
        ent = ds.DirectPV2InputPowerSensor(
            _Dev(), _SnapCoord({"qpigs": {"pv2_input_power": "0"}}, snap)
        )
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        assert ent._attr_native_value is None

    def test_mppt_temperature_from_snapshot(self):
        from custom_components.dess_monitor_local.api.model import (
            DeviceSnapshot,
            Metrics,
        )
        snap = DeviceSnapshot(metrics=Metrics(temp_mppt1=47.0))
        ent = ds.DirectMPPT1TemperatureSensor(
            _Dev(), _SnapCoord({"qpigs": {"mppt1_temperature": "99"}}, snap)
        )
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        assert ent._attr_native_value == 47.0

    def test_mppt_status_enum_from_snapshot(self):
        from custom_components.dess_monitor_local.api.decoders.enums import (
            PI18MPPTStatus,
        )
        from custom_components.dess_monitor_local.api.model import (
            DeviceSnapshot,
            Metrics,
        )
        snap = DeviceSnapshot(metrics=Metrics(mppt1_status=PI18MPPTStatus.Charging))
        ent = ds.DirectMPPT1StatusSensor(
            _Dev(), _SnapCoord({"qpigs": {"mppt1_status": "Abnormal"}}, snap)
        )
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        assert ent._attr_native_value == "Charging"  # snapshot wins over legacy

    def test_battery_power_direction_from_snapshot(self):
        from custom_components.dess_monitor_local.api.decoders.enums import (
            PI18BatteryPowerDirection,
        )
        from custom_components.dess_monitor_local.api.model import (
            DeviceSnapshot,
            Metrics,
        )
        snap = DeviceSnapshot(
            metrics=Metrics(
                battery_power_direction=PI18BatteryPowerDirection.Discharging
            )
        )
        ent = ds.DirectBatteryPowerDirectionSensor(
            _Dev(), _SnapCoord({"qpigs": {"battery_power_direction": "Idle"}}, snap)
        )
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        assert ent._attr_native_value == "Discharging"

    def test_pi18_extras_legacy_fallback(self):
        # No snapshot → parse the folded qpigs string exactly as before.
        ent = ds.DirectPV2InputVoltageSensor(
            _Dev(), _Coord({"qpigs": {"pv2_input_voltage": "118.3"}})
        )
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        assert ent._attr_native_value == 118.3


class TestRemainingQpigsConsumers:
    """Phase C: the last legacy-qpigs/qpiri readers prefer the snapshot and
    degrade gracefully when a protocol omits the section (Phase D prep)."""

    def _snap(self, **metric_kwargs):
        from custom_components.dess_monitor_local.api.model import (
            DeviceSnapshot,
            Metrics,
        )
        return DeviceSnapshot(metrics=Metrics(**metric_kwargs))

    def test_battery_power_from_snapshot(self):
        # −22 A discharge × 27 V → −594 W, built from the signed snapshot.
        snap = self._snap(battery_current=-22.0, battery_voltage=27.0)
        ent = ds.DirectBatteryPowerSensor(_Dev(), _SnapCoord({"qpigs": {}}, snap))
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        assert ent._attr_native_value == pytest.approx(-594.0)

    def test_battery_power_legacy_fallback(self):
        ent = ds.DirectBatteryPowerSensor(
            _Dev(),
            _Coord({"qpigs": {"battery_charging_current": "5",
                              "battery_discharge_current": "0",
                              "battery_voltage": "27"}}),
        )
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        assert ent._attr_native_value == pytest.approx(135.0)

    def test_device_status_sensor_survives_missing_qpigs(self):
        # Phase D: SMG drops its fabricated qpigs → no KeyError, no crash.
        ent = ds.DirectDeviceStatusSensor(_Dev(), _Coord({}))
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        assert ent._attr_native_value == "OK"
        assert ent.extra_state_attributes is not None

    def test_select_output_priority_from_snapshot(self):
        from custom_components.dess_monitor_local import select as sel
        from custom_components.dess_monitor_local.api.decoders.enums import (
            OutputSourcePriority,
        )
        from custom_components.dess_monitor_local.api.model import (
            DeviceSnapshot,
            Ratings,
        )
        snap = DeviceSnapshot(
            ratings=Ratings(output_source_priority=OutputSourcePriority.SBU)
        )
        # Snapshot wins over the legacy qpiri string.
        assert sel.resolve_output_priority(
            {"qpiri": {"output_source_priority": "UtilityFirst"}}, snap
        ) == "SBU"

    def test_select_priority_legacy_fallback(self):
        from custom_components.dess_monitor_local import select as sel
        assert sel.resolve_chrage_source_priority(
            {"qpiri": {"charger_source_priority": "SolarFirst"}}
        ) == "SolarFirst"

    def test_select_resolvers_crash_safe_without_qpiri(self):
        from custom_components.dess_monitor_local import select as sel
        # Phase D: SMG has no qpiri section → None, not AttributeError.
        assert sel.resolve_output_priority({}) is None
        assert sel.resolve_chrage_source_priority({}) is None
        assert sel.resolve_max_utility_charging_current({}) is None


class TestFaultSnapshotMigration:
    """Phase C group 3: the fault summary + warning binary sensors read the
    typed snapshot.faults (canonical, PI18-spelling-corrected) when present."""

    def _faults(self, **kwargs):
        from custom_components.dess_monitor_local.api.model import (
            DeviceSnapshot,
            Faults,
        )
        return DeviceSnapshot(faults=Faults(**kwargs))

    def _from_flags(self, flags):
        from custom_components.dess_monitor_local.api.model import (
            DeviceSnapshot,
            Faults,
            WarningKey,
        )
        return DeviceSnapshot(faults=Faults(warnings=WarningKey.from_flags(flags)))

    # --- fault summary ---
    def test_summary_single_warning_from_snapshot(self):
        from custom_components.dess_monitor_local.api.model import WarningKey
        snap = self._faults(warnings={WarningKey.OVERLOAD})
        # Legacy says clear; the snapshot wins.
        ent = ds.DirectInverterFaultSummarySensor(
            _Dev(), _SnapCoord({"qpiws": {"overload": False}}, snap)
        )
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        assert ent._attr_native_value == "Warning: Overload"

    def test_summary_fault_code_priority_from_snapshot(self):
        snap = self._faults(fault_code=2, fault_description="Over temperature")
        ent = ds.DirectInverterFaultSummarySensor(_Dev(), _SnapCoord({}, snap))
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        assert ent._attr_native_value == "Fault: Over temperature"

    def test_summary_pi18_spelling_now_surfaces(self):
        # The headline bug this group fixes: PI18 warn_fan_lock used to be
        # dropped; via the snapshot it now surfaces as the canonical warning.
        snap = self._from_flags({"warn_fan_lock": True})
        ent = ds.DirectInverterFaultSummarySensor(_Dev(), _SnapCoord({}, snap))
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        assert ent._attr_native_value == "Warning: Fan Locked"

    def test_summary_attributes_canonical(self):
        from custom_components.dess_monitor_local.api.model import WarningKey
        snap = self._faults(warnings={WarningKey.OVERLOAD})
        ent = ds.DirectInverterFaultSummarySensor(_Dev(), _SnapCoord({}, snap))
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        attrs = ent._attr_extra_state_attributes
        assert attrs["overload"] is True
        assert attrs["fan_locked"] is False
        assert attrs["active_count"] == 1

    def test_summary_ok_when_empty(self):
        ent = ds.DirectInverterFaultSummarySensor(_Dev(), _SnapCoord({}, self._faults()))
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        assert ent._attr_native_value == "OK"

    # --- warning binary sensors ---
    def test_warning_flag_sensor_pi18_fix(self):
        # fan_locked binary sensor turns on for PI18 (warn_fan_lock) via the
        # canonical snapshot set — the legacy path missed this.
        snap = self._from_flags({"warn_fan_lock": True})
        ent = bs._WarningFlagBinarySensor(
            _Dev(), _SnapCoord({}, snap),
            flag_key="fan_locked", sensor_suffix="fan_locked",
            name="Fan Locked", device_class=None,
        )
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        assert ent._attr_is_on is True

    def test_any_warning_from_snapshot(self):
        snap_on = self._faults(fault_code=5)
        ent = bs._AnyWarningBinarySensor(_Dev(), _SnapCoord({}, snap_on))
        _neutralise_write(ent)
        ent._handle_coordinator_update()
        assert ent._attr_is_on is True

        ent2 = bs._AnyWarningBinarySensor(_Dev(), _SnapCoord({}, self._faults()))
        _neutralise_write(ent2)
        ent2._handle_coordinator_update()
        assert ent2._attr_is_on is False


class TestSocAvailableWithoutData:
    """HA writes the first state right after adding the entity, possibly
    before the first poll. ``available`` must answer False there: since
    HA 2026.12 an exception at this point removes the entity until restart."""

    @staticmethod
    def _soc(monkeypatch, coordinator_data):
        monkeypatch.setattr(des, "async_track_state_change_event", lambda *a, **k: None)
        coord = _Coord({})
        coord.data = coordinator_data
        return _neutralise_write(
            des.DirectBatteryStateOfChargeSensor(_Dev(), coord, None)
        )

    def test_no_poll_yet(self, monkeypatch):
        assert self._soc(monkeypatch, None).available is False

    def test_inverter_missing_from_data(self, monkeypatch):
        assert self._soc(monkeypatch, {}).available is False

    def test_available_once_data_and_capacity_are_known(self, monkeypatch):
        ent = self._soc(
            monkeypatch, {"easun_4200": {"qpiri": {"bulk_charging_voltage": "56.4"}}}
        )
        ent._restored = True
        ent._estimator.capacity_ah = 100.0
        assert ent.available is True

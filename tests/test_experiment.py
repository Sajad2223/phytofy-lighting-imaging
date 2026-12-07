"""Offline Phase I checks. Synthetic optical data are used ONLY inside tmp/.

Run from the project root: PYTHONDONTWRITEBYTECODE=1 python3 tests/test_experiment.py
No ESP32, serial port, real network endpoint, or real measurements are used.
"""

import argparse
import copy
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
import experiment
import lighting


def measurement(levels, count=9):
    # Explicitly fictional response curves for software verification.
    par = 2 * (levels["blue"] + levels["red"] + levels["white"]) + 1.5 * levels["green"]
    far_red = 0.875 * levels["far_red"]
    return {"at": "2030-01-01T00:00:00+00:00", "operator": "SYNTHETIC TEST",
            "levels": levels.copy(), "par_grid": [par] * count,
            "far_red_grid": [far_red] * count, "power_w": 5 + sum(levels.values()) * 0.2}


def calibrated_data(config, bench):
    data = {"context": lighting.calibration_context(config, bench), "dark": measurement(lighting.OFF),
            "points": {}, "recipes": {}}
    for channel in lighting.CHANNELS[1:]:
        data["points"][channel] = {str(p): measurement(lighting.OFF | {channel: p}) for p in (10, 25, 50, 75, 100)}
    for treatment in lighting.TREATMENTS:
        levels = lighting.propose_recipe(data, treatment, config)["levels"]
        data["recipes"][treatment] = {
            "at": "2030-01-01T00:00:00+00:00", "levels": levels,
            "individual": {channel: measurement(lighting.OFF | {channel: duty}) for channel, duty in levels.items() if duty},
            "combined": measurement(levels), "spectrum_checked": True}
    return data


class FakeAPI:
    def __init__(self, config):
        self.config = config
        self.levels = {b["lamp_id"]: lighting.OFF.copy() for b in config["benches"]}
        self.writes = []
        self.fail_lamps = set()
        self.status = {"ok": True, "dry_run": False, "transmission_allowed": True,
                       "lamps": [{"lamp_id": b["lamp_id"], "serial": b["serial"],
                                  "address": b["address"], "address_configured": True} for b in config["benches"]]}

    def request(self, *args, **kwargs):
        return copy.deepcopy(self.status)

    def set(self, host, lamp_id, *values, **kwargs):
        self.writes.append((lamp_id, values))
        if lamp_id in self.fail_lamps:
            raise RuntimeError("synthetic transport failure")
        self.levels[lamp_id] = dict(zip(lighting.CHANNELS, values))
        return self.response(lamp_id, "applied")

    def read(self, host, lamp_id, *args, **kwargs):
        return self.response(lamp_id, "ok")

    def response(self, lamp_id, result):
        return {"ok": True, "result": result, "lamp_id": lamp_id, "lamp_confirmed": True,
                "readback": {"config": 3, "levels": self.levels[lamp_id].copy()}}


class ExperimentTests(unittest.TestCase):
    def setUp(self):
        (PROJECT / "tmp").mkdir(exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(prefix="phase1-test-", dir=PROJECT / "tmp")
        self.root = Path(self.temporary.name)
        self.addCleanup(self.temporary.cleanup)
        for module in (experiment, lighting):
            patcher = patch.object(module, "ROOT", self.root)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.config = lighting.load_config(PROJECT / "experiment_config.json")
        self.config.update(cultivar="SYNTHETIC", seed_lot="TEST", operator="SOFTWARE TEST",
                           meter_details="FICTIONAL TEST METER", geometry_notes="SYNTHETIC GEOMETRY",
                           tolerances_reviewed=True, independent_benches_verified=True)
        for bench in self.config["benches"]:
            bench.update(serial=900000 + bench["lamp_id"], address=bench["lamp_id"], height_cm=30)
        self.api = FakeAPI(self.config)
        for name, replacement in (("request_json", self.api.request), ("set_lamp_channels", self.api.set),
                                  ("read_lamp_channels", self.api.read)):
            patcher = patch.object(experiment.controller_api, name, side_effect=replacement)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.log = self.root / "events.jsonl"
        self.controller = experiment.Controller(self.config, self.log)

    def store_calibration(self):
        for bench in self.config["benches"]:
            experiment.save_json(lighting.calibration_path(self.config, bench), calibrated_data(self.config, bench))

    def test_targets_dose_and_rotation(self):
        self.assertEqual(self.config["target_par"] * 16 * 3600 / 1e6, 10.08)
        self.assertEqual(self.config["target_par"] * .05, 8.75)
        rotations = [lighting.assignments(self.config, cycle) for cycle in range(1, 7)]
        for cycle in rotations:
            self.assertEqual({treatment for _, treatment in cycle}, set(lighting.TREATMENTS))
        for bench in self.config["benches"]:
            self.assertEqual({treatment for cycle in rotations for b, treatment in cycle if b == bench}, set(lighting.TREATMENTS))
        self.assertEqual(rotations[0], lighting.assignments(self.config, 1))
        with self.assertRaises(ValueError):
            lighting.assignments(self.config, 7)

    def test_configuration_rejects_protocol_changes_and_invalid_parameters(self):
        for field, value in (("duration_days", 14.0), ("target_par", 180), ("grid_points", True),
                             ("calibration_percentages", [10, 10]), ("poll_seconds", float("nan")),
                             ("tolerances_reviewed", "yes"), ("calibration_session", "../outside")):
            config = copy.deepcopy(self.config)
            config[field] = value
            path = self.root / "invalid-config.json"
            path.write_text(json.dumps(config))
            with self.assertRaises(ValueError):
                lighting.load_config(path)

    def test_exact_schedule_and_dst(self):
        start = lighting.parse_start("2030-03-08T06:00:00-05:00")
        events = lighting.schedule_events(start, self.config)
        self.assertEqual(len(events), 28)
        for on, off in zip(events[::2], events[1::2]):
            self.assertEqual((off[0] - on[0]).total_seconds(), 16 * 3600)
        self.assertEqual(lighting.scheduled_state(start - timedelta(microseconds=1), start, self.config), (False, 0))
        self.assertEqual(lighting.scheduled_state(start, start, self.config), (True, 1))
        self.assertEqual(lighting.scheduled_state(start + timedelta(hours=16), start, self.config), (False, 1))
        self.assertEqual(lighting.scheduled_state(start + timedelta(days=14), start, self.config), (False, 15))
        with self.assertRaises(ValueError):
            lighting.parse_start("2030-01-01T06:00:00")

    def test_calibration_candidates_and_all_spectra(self):
        data = calibrated_data(self.config, self.config["benches"][0])
        for treatment in lighting.TREATMENTS:
            candidate = lighting.propose_recipe(data, treatment, self.config)
            lighting.validate_levels(candidate["levels"])
            checked = lighting.verified_recipe(data, treatment, self.config)
            self.assertTrue(checked["assessment"]["accepted"])
        curve = lighting.channel_curve(data, "blue", self.config)
        self.assertEqual(min(p["percent"] for p in curve), 10)  # No interpolation from zero.
        self.assertEqual(max(p["percent"] for p in curve), 100)
        data["points"]["blue"]["25"]["par_grid"] = [1] * 9
        with self.assertRaisesRegex(ValueError, "increase"):
            lighting.channel_curve(data, "blue", self.config)

    def test_calibration_rejects_missing_wrong_and_nonfinite_data(self):
        data = calibrated_data(self.config, self.config["benches"][0])
        for bad in (-1, float("nan"), float("inf"), True):
            altered = copy.deepcopy(data)
            altered["recipes"]["S1"]["combined"]["par_grid"][0] = bad
            with self.assertRaises(ValueError):
                lighting.verified_recipe(altered, "S1", self.config)
        altered = copy.deepcopy(data)
        altered["recipes"]["S2"]["levels"]["red"] -= 1
        with self.assertRaisesRegex(ValueError, "PWM"):
            lighting.verified_recipe(altered, "S2", self.config)
        altered = copy.deepcopy(data)
        altered["recipes"]["S2"]["combined"]["par_grid"] = [80] * 9
        with self.assertRaisesRegex(ValueError, "PAR"):
            lighting.verified_recipe(altered, "S2", self.config)
        altered = copy.deepcopy(data)
        altered["recipes"]["S2"]["spectrum_checked"] = False
        with self.assertRaisesRegex(ValueError, "spectral"):
            lighting.verified_recipe(altered, "S2", self.config)
        altered = copy.deepcopy(data)
        altered["dark"]["par_grid"][0] = 2
        with self.assertRaisesRegex(ValueError, "Dark"):
            lighting.verified_recipe(altered, "S1", self.config)
        altered = copy.deepcopy(data)
        altered["recipes"]["S6"]["individual"]["far_red"]["far_red_grid"] = [3] * 9
        with self.assertRaisesRegex(ValueError, "far-red"):
            lighting.verified_recipe(altered, "S6", self.config)
        altered = copy.deepcopy(data)
        altered["recipes"]["S4"]["combined"]["par_grid"] = [20, 100, 300, 90, 175, 240, 230, 200, 220]
        with self.assertRaisesRegex(ValueError, "spatial"):
            lighting.verified_recipe(altered, "S4", self.config)

    def test_context_mismatch_and_recipe_completeness(self):
        plan = experiment.prepare_plan(self.config, 1)
        with self.assertRaisesRegex(ValueError, "six"):
            experiment.live_run_requirements(self.config, plan)
        self.store_calibration()
        plan = experiment.prepare_plan(self.config, 1)
        experiment.live_run_requirements(self.config, plan)
        self.config["benches"][0]["height_cm"] = 31
        with self.assertRaisesRegex(ValueError, "context"):
            lighting.load_calibration(self.config, self.config["benches"][0])

    def test_preflight_identity_dry_run_and_pwm_confirmation(self):
        bench = self.config["benches"][0]
        self.controller.set(bench, lighting.OFF | {"white": 10})
        self.assertEqual(len(self.api.writes), 1)
        self.api.status["lamps"][0]["serial"] += 1
        with self.assertRaisesRegex(RuntimeError, "binding"):
            self.controller.set(bench, lighting.OFF)
        self.assertEqual(len(self.api.writes), 1)
        self.api.status["lamps"][0]["serial"] = bench["serial"]
        self.api.status["dry_run"] = True
        with self.assertRaises(RuntimeError):
            self.controller.set(bench, lighting.OFF)
        reply = self.api.response(1, "applied")
        for change in ({"lamp_confirmed": False}, {"result": "dry_run"}, {"lamp_id": 2}, {"readback": {"config": 0, "levels": lighting.OFF}}):
            with self.assertRaises(RuntimeError):
                self.controller.check_reply(reply | change, 1, lighting.OFF, True)

    def test_stop_attempts_other_lamps_after_failure_or_log_error(self):
        self.api.fail_lamps.add(1)
        with patch.object(experiment, "log_event", side_effect=OSError("synthetic disk full")), patch("sys.stdout", new=io.StringIO()), patch("sys.stderr", new=io.StringIO()):
            self.assertFalse(self.controller.off_all(self.config["benches"]))
        self.assertEqual([lamp for lamp, _ in self.api.writes], [1, 2, 3, 4, 5, 6])
        self.assertTrue(all(values == (0, 0, 0, 0, 0, 0) for _, values in self.api.writes))

    def test_dry_modes_never_use_http(self):
        with patch.object(experiment.controller_api, "request_json", side_effect=AssertionError("network used")), patch.object(experiment.controller_api, "set_lamp_channels", side_effect=AssertionError("write used")), patch("sys.stdout", new=io.StringIO()):
            experiment.calibrate(self.config, argparse.Namespace(lamp=1, channel="blue", percent=10, live=False))
            experiment.run_experiment(self.config, argparse.Namespace(start="2030-01-01T06:00:00-05:00", cycle=1,
                                      run_id="dry-test", resume=False, live=False))
        records = [json.loads(line) for line in (self.root / "results/experiments/dry-test/events.jsonl").read_text().splitlines()]
        self.assertEqual(len(records), 168)
        self.assertTrue(any(row["levels"] is None for row in records))
        self.assertTrue(all(row["event"] == "simulated_transition" for row in records))

    def test_guided_measurements_preserve_data_and_turn_off(self):
        bench = self.config["benches"][0]
        args = argparse.Namespace(lamp=1, channel="off", percent=None, live=True, replace=False)
        def acquire(controller, selected, levels):
            controller.set(selected, levels)
            return measurement(levels)
        with patch.object(experiment, "acquire_measurement", side_effect=acquire), patch("sys.stdout", new=io.StringIO()):
            experiment.calibrate(self.config, args)
            args.channel, args.percent = "white", 10
            experiment.calibrate(self.config, args)
            args.percent = 100
            experiment.calibrate(self.config, args)
            verification = argparse.Namespace(lamp=1, treatment="S1", levels=None, live=True, replace=False)
            with patch("builtins.input", return_value="yes"):
                experiment.verify(self.config, verification)
        data = lighting.load_calibration(self.config, bench)
        self.assertTrue(lighting.verified_recipe(data, "S1", self.config)["assessment"]["accepted"])
        self.assertEqual(self.api.levels[1], lighting.OFF)
        with patch("sys.stdout", new=io.StringIO()), self.assertRaisesRegex(ValueError, "already exists"):
            experiment.calibrate(self.config, args)

    def test_complete_fourteen_day_scheduler_with_virtual_clock(self):
        self.store_calibration()
        config = copy.deepcopy(self.config)
        config.update(poll_seconds=28800, max_clock_gap_seconds=30000)
        plan = experiment.prepare_plan(config, 1)
        start = lighting.parse_start("2030-01-01T06:00:00-05:00")
        clock = [start - timedelta(minutes=1), 0.0]
        def sleep(seconds):
            clock[0] += timedelta(seconds=seconds)
            clock[1] += seconds
        with patch.object(experiment, "utc_now", side_effect=lambda: clock[0]), patch.object(experiment.time, "monotonic", side_effect=lambda: clock[1]), patch.object(experiment.time, "sleep", side_effect=sleep), patch.object(experiment, "log_event"), patch("sys.stdout", new=io.StringIO()):
            experiment.run_loop(config, plan, start, self.controller)
        for lamp in range(1, 7):
            writes = [levels for target, levels in self.api.writes if target == lamp]
            self.assertEqual(sum(any(levels) for levels in writes), 14)
            self.assertEqual(sum(not any(levels) for levels in writes), 15)  # Initial off + fourteen nights.
            self.assertFalse(any(writes[-1]))

    def test_clock_gap_stops_without_replaying_commands(self):
        self.store_calibration()
        plan = experiment.prepare_plan(self.config, 1)
        start = lighting.parse_start("2030-01-01T00:00:00Z")
        clock = [start, 0.0]
        def sleep(seconds):
            clock[0] += timedelta(seconds=100)
            clock[1] += 100
        with patch.object(experiment, "utc_now", side_effect=lambda: clock[0]), patch.object(experiment.time, "monotonic", side_effect=lambda: clock[1]), patch.object(experiment.time, "sleep", side_effect=sleep), patch.object(experiment, "log_event"), patch("sys.stdout", new=io.StringIO()), self.assertRaisesRegex(RuntimeError, "gap"):
            experiment.run_loop(self.config, plan, start, self.controller)
        self.assertEqual(len(self.api.writes), 6)

    def test_readback_mismatch_stops_without_rewriting(self):
        self.store_calibration()
        plan = experiment.prepare_plan(self.config, 1)
        start = lighting.parse_start("2030-01-01T00:00:00Z")
        bad = {"result": "ok", "lamp_confirmed": True, "lamp_id": 1,
               "readback": {"config": 3, "levels": lighting.OFF}}
        with patch.object(experiment, "utc_now", return_value=start), patch.object(experiment, "log_event"), patch.object(experiment.controller_api, "read_lamp_channels", return_value=bad), patch("sys.stdout", new=io.StringIO()), self.assertRaisesRegex(RuntimeError, "confirmation"):
            experiment.run_loop(self.config, plan, start, self.controller)
        self.assertEqual(len(self.api.writes), 6)

    def test_resume_uses_only_current_state_and_group_delay_stops(self):
        self.store_calibration()
        plan = experiment.prepare_plan(self.config, 1)
        start = lighting.parse_start("2030-01-01T00:00:00Z")
        for hours, expected_on in ((8, True), (20, False)):
            self.api.writes.clear()
            with patch.object(experiment, "utc_now", return_value=start + timedelta(hours=hours)), patch.object(experiment, "log_event"), patch.object(experiment.time, "sleep", side_effect=KeyboardInterrupt), patch("sys.stdout", new=io.StringIO()), self.assertRaises(KeyboardInterrupt):
                experiment.run_loop(self.config, plan, start, self.controller)
            self.assertEqual(len(self.api.writes), 6)
            self.assertTrue(all(bool(any(levels)) == expected_on for _, levels in self.api.writes))
        self.api.writes.clear()
        clock = [start]
        original_set = self.controller.set
        def slow_set(bench, levels):
            result = original_set(bench, levels)
            clock[0] += timedelta(seconds=31)
            return result
        with patch.object(experiment, "utc_now", side_effect=lambda: clock[0]), patch.object(self.controller, "set", side_effect=slow_set), patch.object(experiment, "log_event"), self.assertRaisesRegex(RuntimeError, "timing"):
            experiment.run_loop(self.config, plan, start, self.controller)
        self.assertEqual(len(self.api.writes), 1)

    def test_failed_run_cleanup_and_changed_resume_rejected(self):
        self.store_calibration()
        args = argparse.Namespace(start=(experiment.utc_now() + timedelta(days=1)).isoformat(), cycle=1,
                                  run_id="fault-test", live=True, resume=False)
        def fail(config, plan, start, controller):
            controller.set(config["benches"][0], lighting.OFF | {"white": 10})
            raise RuntimeError("synthetic read failure")
        with patch.object(experiment, "run_loop", side_effect=fail), patch("sys.stdout", new=io.StringIO()), self.assertRaisesRegex(RuntimeError, "synthetic"):
            experiment.run_experiment(self.config, args)
        self.assertEqual(len(self.api.writes), 7)
        self.assertTrue(all(not any(values) for _, values in self.api.writes[1:]))
        args.resume = True
        changed = copy.deepcopy(self.config)
        changed["operator"] = "changed"
        with self.assertRaisesRegex(ValueError, "changed"):
            experiment.run_experiment(changed, args)

    def test_report_units_gaps_and_daily_boundaries(self):
        folder = self.root / "report"
        folder.mkdir()
        start = lighting.parse_start("2030-01-01T00:00:00Z")
        experiment.save_json(folder / "manifest.json", {"mode": "live", "start_utc": start.isoformat(),
                            "config": self.config, "plan": {"target_daily_par_dli": 10.08}})
        records = []
        for seconds in (86370, 86430, 86530):
            records.append({"at": (start + timedelta(seconds=seconds)).isoformat(), "event": "sample", "bench": "B1",
                            "estimated_par": 175, "estimated_power_w": 100})
        records.append({"event": "run_interrupted"})
        records.append({"at": (start + timedelta(seconds=86560)).isoformat(), "event": "sample", "bench": "B1",
                        "estimated_par": 175, "estimated_power_w": 100})
        (folder / "events.jsonl").write_text("\n".join(json.dumps(row) for row in records) + "\n")
        result = experiment.report(folder)["benches"]["B1"]
        self.assertEqual(result["covered_seconds"], 60)
        self.assertEqual(result["unobserved_gap_seconds"], 130)
        self.assertAlmostEqual(result["estimated_par_mol_m2"], .0105)
        self.assertAlmostEqual(result["estimated_kwh"], 100 * 60 / 3.6e6)
        self.assertEqual(result["days"]["1"]["covered_seconds"], 30)
        self.assertEqual(result["days"]["2"]["covered_seconds"], 30)


if __name__ == "__main__":
    unittest.main(verbosity=2)

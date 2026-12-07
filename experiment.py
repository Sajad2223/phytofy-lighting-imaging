"""Guided lamp calibration and the 14-day Phase I experiment. Dry run by default."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import sys
import tempfile
import time
from urllib.parse import urlsplit

import example as controller_api
from lighting import (ROOT, CHANNELS, OFF, TREATMENTS, assignments, assess_recipe,
                      calibration_path, check_dark, finite_number, load_calibration,
                      load_config, measurement_stats, parse_start, propose_recipe,
                      require_bench, schedule_events, scheduled_state, validate_levels,
                      verified_recipe)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def request_stop(signum, frame) -> None:
    """Let ordinary termination run the same cleanup as Ctrl+C (not SIGKILL)."""
    raise KeyboardInterrupt(f"termination signal {signum}")


def save_json(path: Path, value: dict) -> None:
    """Replace a data file atomically; intermediate files stay under project tmp/."""
    path.parent.mkdir(parents=True, exist_ok=True)
    (ROOT / "tmp").mkdir(exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=ROOT / "tmp", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(value, stream, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def log_event(path: Path, event: str, **fields) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as stream:
        stream.write(json.dumps({"at": utc_now().isoformat(), "event": event, **fields}, allow_nan=False) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


@contextmanager
def controller_lock():
    """Prevent two experiment.py processes on this Mac from driving the same bus."""
    (ROOT / "tmp").mkdir(exist_ok=True)
    with (ROOT / "tmp/experiment-controller.lock").open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError("Another experiment.py process is using the controller") from error
        try:
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


class Controller:
    """Use the existing HTTP API; require exact identity and PWM confirmation."""

    def __init__(self, config: dict, log_path: Path):
        self.config = config
        self.host = config["host"].rstrip("/")
        self.key = os.environ.get("PHYTOFY_API_KEY", "")
        self.log_path = log_path
        self.touched = set()
        parsed = urlsplit(self.host)
        if (parsed.scheme != "http" or not parsed.hostname or parsed.path or parsed.query
                or parsed.fragment or parsed.username or parsed.password):
            raise ValueError("host must be http://ESP32_IP[:port]")

    def preflight(self, benches: list[dict]) -> dict:
        status = controller_api.request_json(self.host, "/api/status", api_key=self.key)
        if status.get("dry_run") is not False or status.get("transmission_allowed") is not True:
            raise RuntimeError("ESP32 must be the commissioned live esp32dev controller")
        slots = {slot["lamp_id"]: slot for slot in status.get("lamps", [])}
        for bench in benches:
            require_bench(bench)
            slot = slots.get(bench["lamp_id"], {})
            if (slot.get("address_configured") is not True or slot.get("serial") != bench["serial"]
                    or slot.get("address") != bench["address"]):
                raise RuntimeError(f"{bench['bench']}: verified binding is missing or changed; commission explicitly")
        return status

    @staticmethod
    def check_reply(reply: dict, lamp_id: int, levels: dict, writing: bool) -> None:
        readback = reply.get("readback") or {}
        if (reply.get("result") != ("applied" if writing else "ok")
                or reply.get("lamp_confirmed") is not True or reply.get("lamp_id") != lamp_id
                or readback.get("config") != 3 or readback.get("levels") != levels):
            raise RuntimeError(f"Lamp {lamp_id}: missing or mismatched confirmation: {reply!r}")

    def set(self, bench: dict, levels: dict) -> dict:
        validate_levels(levels)
        self.preflight([bench])
        log_event(self.log_path, "command_intent", bench=bench["bench"], lamp_id=bench["lamp_id"], levels=levels)
        # A timeout after this point can still mean that the lamp changed.
        self.touched.add(bench["lamp_id"])
        reply = controller_api.set_lamp_channels(self.host, bench["lamp_id"],
                                                *(levels[c] for c in CHANNELS), api_key=self.key)
        log_event(self.log_path, "command_response", bench=bench["bench"], reply=reply)
        self.check_reply(reply, bench["lamp_id"], levels, writing=True)
        return reply

    def read(self, bench: dict, levels: dict) -> dict:
        reply = controller_api.read_lamp_channels(self.host, bench["lamp_id"], self.key)
        self.check_reply(reply, bench["lamp_id"], levels, writing=False)
        return reply

    def off_all(self, benches: list[dict]) -> bool:
        """Attempt all selected lamps independently, even if logging or one lamp fails."""
        success = True
        for bench in benches:
            try:
                self.preflight([bench])
                reply = controller_api.set_lamp_channels(self.host, bench["lamp_id"], 0, 0, 0, 0, 0, 0, api_key=self.key)
                self.check_reply(reply, bench["lamp_id"], OFF, writing=True)
                event, detail = "off_confirmed", {"reply": reply}
                print(f"{bench['bench']}: off confirmed")
            except (ValueError, RuntimeError, OSError) as error:
                success = False
                event, detail = "off_unconfirmed", {"error": str(error)}
                print(f"{bench['bench']}: OFF NOT CONFIRMED; inspect the lamp. {error}", file=sys.stderr)
            try:
                log_event(self.log_path, event, bench=bench["bench"], lamp_id=bench["lamp_id"], **detail)
            except OSError as error:
                print(f"Could not save shutdown log: {error}", file=sys.stderr)
                success = False
        return success


def prompt_values(label: str, count: int) -> list[float]:
    while True:
        try:
            values = [float(value) for value in input(f"{label} ({count} values, spaces or commas): ").replace(",", " ").split()]
            if len(values) != count:
                raise ValueError(f"Expected {count} readings")
            for value in values:
                finite_number(value, label)
            return values
        except ValueError as error:
            print(error)


def acquire_measurement(controller: Controller, bench: dict, levels: dict) -> dict:
    config = controller.config
    print(f"\n{bench['bench']} requested PWM: {levels}")
    controller.set(bench, levels)
    print(f"Wait {config['warmup_seconds']} seconds, then check stabilization on the instrument.")
    time.sleep(config["warmup_seconds"])
    controller.read(bench, levels)
    input("Continue waiting if output is drifting. Press Enter once stable: ")
    record = {"at": utc_now().isoformat(), "operator": config["operator"], "levels": levels,
              "par_grid": prompt_values("400-700 nm PAR, umol/m2/s", config["grid_points"]),
              "far_red_grid": prompt_values("700-750 nm photon flux, umol/m2/s", config["grid_points"]),
              "power_w": prompt_values("Whole-fixture AC power, watts", 1)[0]}
    controller.read(bench, levels)
    log_event(controller.log_path, "optical_measurement", bench=bench["bench"], measurement=record)
    print(json.dumps(measurement_stats(record, config), indent=2))
    return record


def measurement_setup(config: dict, bench: dict) -> None:
    require_bench(bench)
    for field in ("operator", "meter_details", "geometry_notes"):
        if not config[field].strip():
            raise ValueError(f"Fill {field} in experiment_config.json before measuring")


def calibrate(config: dict, args) -> None:
    bench = next(b for b in config["benches"] if b["lamp_id"] == args.lamp)
    percentages = [0] if args.channel == "off" else ([args.percent] if args.percent is not None else config["calibration_percentages"])
    if args.channel == "off" and args.percent not in (None, 0):
        raise ValueError("Off calibration uses zero on every channel")
    if args.channel != "off" and any(not 1 <= n <= 100 for n in percentages):
        raise ValueError("Positive calibration PWM must be 1..100")
    print(f"Calibration plan: {bench['bench']}, {args.channel}, PWM {percentages}; UV-A stays off.")
    if not args.live:
        print("DRY RUN: no HTTP requests or measurements. Add --live only when the meters and bench are ready.")
        return
    measurement_setup(config, bench)
    data = load_calibration(config, bench)
    if args.channel != "off":
        check_dark(data, config)
    for percent in percentages:
        existing = data["dark"] if args.channel == "off" else data["points"].get(args.channel, {}).get(str(percent))
        if existing and not args.replace:
            raise ValueError(f"A measurement already exists at {percent}%; use --replace or a new session")
    path = calibration_path(config, bench)
    controller = Controller(config, path.parent / "events.jsonl")
    controller.preflight([bench])
    with controller_lock():
        try:
            for percent in percentages:
                levels = OFF.copy()
                if args.channel != "off":
                    levels[args.channel] = percent
                record = acquire_measurement(controller, bench, levels)
                if args.channel == "off":
                    data["dark"] = record
                    data["points"] = {}  # A new background invalidates the old channel curves.
                else:
                    data["points"].setdefault(args.channel, {})[str(percent)] = record
                data["recipes"] = {}  # Preserve raw history in events.jsonl; require re-verification.
                save_json(path, data)
        finally:
            if controller.touched and not controller.off_all([bench]):
                raise RuntimeError("Calibration ended with unconfirmed off; inspect the fixture")
    print(f"Saved measured data: {path.relative_to(ROOT)}")


def verify(config: dict, args) -> None:
    bench = next(b for b in config["benches"] if b["lamp_id"] == args.lamp)
    data = load_calibration(config, bench)
    check_dark(data, config)
    if args.levels is None:
        candidate = propose_recipe(data, args.treatment, config)
        levels = candidate["levels"]
        print("Candidate from measured curves (predictions, not final optical verification):")
        print(json.dumps(candidate, indent=2))
    else:
        levels = dict(zip(CHANNELS, args.levels))
    validate_levels(levels)
    active = set(TREATMENTS[args.treatment]) | ({"far_red"} if args.treatment == "S6" else set())
    if {c for c, value in levels.items() if value} != active:
        raise ValueError("PWM settings do not use exactly the channels of this treatment")
    if not args.live:
        print("DRY RUN: verification would measure each active channel, then the combined recipe. No HTTP requests.")
        return
    measurement_setup(config, bench)
    if args.treatment in data["recipes"] and not args.replace:
        raise ValueError("Verification already exists; use --replace to record another measurement")
    path = calibration_path(config, bench)
    controller = Controller(config, path.parent / "events.jsonl")
    controller.preflight([bench])
    record = {"at": utc_now().isoformat(), "levels": levels, "individual": {}}
    with controller_lock():
        try:
            for channel in CHANNELS:
                if channel in active:
                    single = OFF | {channel: levels[channel]}
                    record["individual"][channel] = acquire_measurement(controller, bench, single)
            record["combined"] = (next(iter(record["individual"].values())) if len(active) == 1
                                  else acquire_measurement(controller, bench, levels))
            record["spectrum_checked"] = input(
                "Did spectral measurements verify channel identity, bands and absence of unwanted output? [yes/no]: "
            ).strip().lower() == "yes"
            record["assessment"] = assess_recipe(record, data["dark"], args.treatment, config)
            data["recipes"][args.treatment] = record
            save_json(path, data)
            log_event(controller.log_path, "recipe_verification", bench=bench["bench"], treatment=args.treatment, record=record)
        finally:
            if controller.touched and not controller.off_all([bench]):
                raise RuntimeError("Verification ended with unconfirmed off; inspect the fixture")
    print(json.dumps(record["assessment"], indent=2))
    if not record["assessment"]["accepted"]:
        raise ValueError("Recipe failed the configured checks; adjust levels/geometry and verify again")


def prepare_plan(config: dict, cycle: int) -> dict:
    rows = []
    for bench, treatment in assignments(config, cycle):
        row = {"bench": bench, "treatment": treatment,
               "target_channel_par": {c: config["target_par"] * fraction for c, fraction in TREATMENTS[treatment].items()},
               "target_far_red_supplement": config["target_par"] * config["far_red_ratio"] if treatment == "S6" else 0,
               "recipe": None}
        try:
            require_bench(bench)
            row["recipe"] = verified_recipe(load_calibration(config, bench), treatment, config)
            row["readiness"] = "verified measurements available"
        except (ValueError, KeyError) as error:
            row["readiness"] = str(error)
        rows.append(row)
    return {"cycle": cycle, "days": config["duration_days"], "light_hours": config["light_hours"],
            "target_daily_par_dli": config["target_par"] * config["light_hours"] * 3600 / 1e6,
            "benches": rows}


def live_run_requirements(config: dict, plan: dict) -> None:
    for field in ("cultivar", "seed_lot", "operator"):
        if not config[field].strip():
            raise ValueError(f"Enter {field} before starting the plant experiment")
    if not config["tolerances_reviewed"] or not config["independent_benches_verified"]:
        raise ValueError("Review the proposed tolerances and verify light isolation, then set the two review flags")
    missing = [f"{row['bench']['bench']}: {row['readiness']}" for row in plan["benches"] if row["recipe"] is None]
    if missing:
        raise ValueError("Live run requires all six measured recipes:\n" + "\n".join(missing))


def record_sample(path: Path, row: dict, on: bool, reply: dict, day: int) -> None:
    recipe = row["recipe"]
    stats = recipe["assessment"]["measured"] if on else recipe["dark"]
    log_event(path, "sample", bench=row["bench"]["bench"], lamp_id=row["bench"]["lamp_id"],
              treatment=row["treatment"], day=day, on=on, readback=reply["readback"],
              estimated_par=stats["par"], estimated_power_w=stats["power_w"],
              estimate_basis="static canopy calibration; not a live optical or power measurement")


def run_loop(config: dict, plan: dict, start: datetime, controller: Controller) -> None:
    """Supervised host scheduling. Stop on faults; never retry uncertain writes."""
    end = start + timedelta(days=config["duration_days"])
    rows = plan["benches"]
    benches = [row["bench"] for row in rows]
    current_on = None
    previous_wall, previous_mono = utc_now(), time.monotonic()
    while True:
        now, monotonic = utc_now(), time.monotonic()
        wall_delta = (now - previous_wall).total_seconds()
        elapsed = monotonic - previous_mono
        if wall_delta > config["max_clock_gap_seconds"] or abs(wall_delta - elapsed) > 5:
            raise RuntimeError("Clock discontinuity or long execution gap; illumination during the gap is uncertain")
        previous_wall, previous_mono = now, monotonic
        desired_on, day = scheduled_state(now, start, config)
        if desired_on != current_on:
            # Permit the first explicit resume to adopt only the CURRENT state.
            boundaries = [t for t, _, _ in schedule_events(start, config) if t <= now]
            if current_on is not None and boundaries and (now - boundaries[-1]).total_seconds() > config["max_transition_delay_seconds"]:
                raise RuntimeError("Missed a scheduled transition; stopping instead of inventing a replacement dose")
            transition_start = boundaries[-1] if current_on is not None and boundaries else now
            for row in rows:
                if scheduled_state(utc_now(), start, config)[0] != desired_on:
                    raise RuntimeError("Schedule changed during a group update; stop and review timing")
                levels = row["recipe"]["levels"] if desired_on else OFF
                reply = controller.set(row["bench"], levels)
                record_sample(controller.log_path, row, desired_on, reply, day)
                if (utc_now() - transition_start).total_seconds() > config["max_transition_delay_seconds"]:
                    raise RuntimeError("A group update exceeded the configured timing tolerance")
                if scheduled_state(utc_now(), start, config)[0] != desired_on:
                    raise RuntimeError("Schedule changed before group confirmation; stopping")
            current_on = desired_on
            print(f"{utc_now().isoformat()} day {day}: {'LIGHT' if desired_on else 'DARK'} confirmed on six fixtures", flush=True)
        if now >= end:
            log_event(controller.log_path, "schedule_complete")
            return
        controller.preflight(benches)  # Detect ESP32 resets or changed bindings.
        for row in rows:
            if scheduled_state(utc_now(), start, config)[0] != current_on:
                break  # Give the transition priority over another read request.
            levels = row["recipe"]["levels"] if current_on else OFF
            reply = controller.read(row["bench"], levels)
            record_sample(controller.log_path, row, current_on, reply, day)
        now = utc_now()
        upcoming = [t for t, _, _ in schedule_events(start, config) if t > now] + [end]
        wait = min(config["poll_seconds"], max(0.05, (min(upcoming) - now).total_seconds()))
        time.sleep(wait)


def run_experiment(config: dict, args) -> None:
    start = parse_start(args.start)
    plan = prepare_plan(config, args.cycle)
    run_id = args.run_id or ("live_" if args.live else "dry_") + utc_now().strftime("%Y%m%dT%H%M%S%fZ")
    if not run_id or any(not (c.isascii() and (c.isalnum() or c in "_-")) for c in run_id):
        raise ValueError("run-id must contain letters, digits, underscores or hyphens")
    if args.resume and (not args.live or not args.run_id):
        raise ValueError("Resume requires --live and the existing --run-id")
    if args.live:
        live_run_requirements(config, plan)
        if start <= utc_now() and not args.resume:
            raise ValueError("Choose a future start; an interrupted run requires explicit --resume")
    snapshot = {"mode": "live" if args.live else "dry_run", "start_utc": start.isoformat(),
                "config": config, "plan": plan}
    digest = hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()
    folder = ROOT / "results" / "experiments" / run_id
    if args.resume:
        prior = json.loads((folder / "manifest.json").read_text())
        if prior.get("sha256") != digest:
            raise ValueError("Configuration, start, cycle or calibration changed; do not resume this run")
    else:
        folder.mkdir(parents=True, exist_ok=False)
        save_json(folder / "manifest.json", snapshot | {"sha256": digest})
    log_path = folder / "events.jsonl"
    if not args.live:
        for at, on, day in schedule_events(start, config):
            for row in plan["benches"]:
                levels = (row["recipe"]["levels"] if row["recipe"] else None) if on else OFF
                log_event(log_path, "simulated_transition", scheduled_at=at.isoformat(), day=day,
                          bench=row["bench"]["bench"], treatment=row["treatment"], levels=levels,
                          note="No HTTP request; null levels mean calibration is still required")
        print(f"DRY RUN: 14-day schedule saved to {folder.relative_to(ROOT)}. No network requests.")
        return
    controller = Controller(config, log_path)
    benches = [row["bench"] for row in plan["benches"]]
    with controller_lock():
        controller.preflight(benches)
        if args.resume:
            log_event(log_path, "explicit_resume", warning="Gap since previous process is unobserved; no missed light is replayed")
        else:
            log_event(log_path, "run_started")
        print("Live supervised run. Keep this computer awake. Ctrl+C requests off on all six fixtures.", flush=True)
        try:
            run_loop(config, plan, start, controller)
        except BaseException as error:
            try:
                log_event(log_path, "run_interrupted", error=str(error) or type(error).__name__)
            finally:
                if controller.touched:
                    controller.off_all(benches)
            raise
        else:
            if not controller.off_all(benches):
                raise RuntimeError("Schedule finished but final off was not confirmed on every lamp")
            log_event(log_path, "run_finished_off_confirmed")
    print(f"Run ended. Logs: {folder.relative_to(ROOT)}")


def report(folder: Path) -> dict:
    """Integrate static-calibration estimates between nearby confirmed samples.

    Long gaps and process restarts are unobserved. No measured-energy claim is made.
    """
    manifest = json.loads((folder / "manifest.json").read_text())
    result = {"mode": manifest["mode"], "basis": "static calibration, assuming settings hold between close readbacks",
              "planned_daily_par_dli": manifest["plan"]["target_daily_par_dli"], "benches": {}}
    previous, interrupted = {}, set()
    start = parse_start(manifest["start_utc"])
    gap_limit = manifest["config"]["max_clock_gap_seconds"]
    with (folder / "events.jsonl").open() as stream:
        for line in stream:
            entry = json.loads(line)
            if entry["event"] in ("run_started", "run_interrupted", "explicit_resume"):
                interrupted.update(previous)
            if entry["event"] in ("off_confirmed", "off_unconfirmed"):
                interrupted.add(entry["bench"])
            if entry["event"] != "sample":
                continue
            bench = entry["bench"]
            totals = result["benches"].setdefault(bench, {"covered_seconds": 0, "unobserved_gap_seconds": 0,
                                                        "estimated_par_mol_m2": 0, "estimated_kwh": 0, "days": {}})
            if bench in previous:
                old = previous[bench]
                seconds = (parse_start(entry["at"]) - parse_start(old["at"])).total_seconds()
                if 0 <= seconds <= gap_limit and bench not in interrupted:
                    totals["covered_seconds"] += seconds
                    totals["estimated_par_mol_m2"] += old["estimated_par"] * seconds / 1e6
                    totals["estimated_kwh"] += old["estimated_power_w"] * seconds / 3.6e6
                    cursor, until = parse_start(old["at"]), parse_start(entry["at"])
                    while cursor < until:
                        day_index = int((cursor - start).total_seconds() // 86400)
                        boundary = start + timedelta(days=day_index + 1)
                        stop = min(until, boundary)
                        if 0 <= day_index < manifest["config"]["duration_days"]:
                            day = totals["days"].setdefault(str(day_index + 1), {
                                "covered_seconds": 0, "estimated_dli_over_covered_time": 0, "estimated_kwh": 0})
                            duration = (stop - cursor).total_seconds()
                            day["covered_seconds"] += duration
                            day["estimated_dli_over_covered_time"] += old["estimated_par"] * duration / 1e6
                            day["estimated_kwh"] += old["estimated_power_w"] * duration / 3.6e6
                        cursor = stop
                else:
                    totals["unobserved_gap_seconds"] += max(0, seconds)
            previous[bench] = entry
            interrupted.discard(bench)
    result["limitation"] = "No integration before first/after last sample or across interruptions; no inferred energy for missing data. Use an AC energy meter for measured kWh."
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "experiment_config.json")
    sub = parser.add_subparsers(dest="command", required=True)
    plan_parser = sub.add_parser("plan", help="Show targets, randomized rotation and calibration readiness; no network")
    plan_parser.add_argument("--cycle", type=int, default=1)
    cal = sub.add_parser("calibrate", help="Measure all-off or an individual channel curve")
    cal.add_argument("--lamp", type=int, choices=range(1, 7), required=True)
    cal.add_argument("--channel", choices=("off", "blue", "green", "red", "far_red", "white"), required=True)
    cal.add_argument("--percent", type=int)
    cal.add_argument("--replace", action="store_true")
    cal.add_argument("--live", action="store_true")
    verification = sub.add_parser("verify", help="Measure a candidate treatment before accepting it")
    verification.add_argument("--lamp", type=int, choices=range(1, 7), required=True)
    verification.add_argument("--treatment", choices=TREATMENTS, required=True)
    verification.add_argument("--levels", nargs=6, type=int, metavar=("UV", "BLUE", "GREEN", "RED", "FR", "WHITE"))
    verification.add_argument("--replace", action="store_true")
    verification.add_argument("--live", action="store_true")
    run = sub.add_parser("run", help="Simulate the complete schedule, or run it with --live")
    run.add_argument("--cycle", type=int, default=1)
    run.add_argument("--start", required=True, help="Lights-on ISO timestamp including UTC offset")
    run.add_argument("--run-id")
    run.add_argument("--resume", action="store_true")
    run.add_argument("--live", action="store_true")
    off = sub.add_parser("off", help="Request off on one or all configured, identity-checked lamps")
    off.add_argument("--lamp", type=int, choices=range(1, 7))
    off.add_argument("--live", action="store_true")
    reporting = sub.add_parser("report", help="Summarize recorded coverage and calibration-based dose/energy estimates")
    reporting.add_argument("run_folder", type=Path)
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGHUP, request_stop)
    try:
        if args.command == "report":
            print(json.dumps(report(args.run_folder), indent=2))
            return
        config = load_config(args.config)
        if args.command == "plan":
            plan = prepare_plan(config, args.cycle)
            print(f"Phase I, cycle {args.cycle}: 14 days, 16 h light / 8 h dark; target PAR DLI 10.08 mol/m2/day")
            print("Targets below are photon fluxes in umol/m2/s, NOT dimming percentages.")
            for row in plan["benches"]:
                targets = ", ".join(f"{name}={value:g}" for name, value in row["target_channel_par"].items())
                print(f"{row['bench']['bench']} | lamp {row['bench']['lamp_id']} | {row['treatment']} | "
                      f"{targets}; FR supplement={row['target_far_red_supplement']:g} | {row['readiness']}")
        elif args.command == "calibrate":
            calibrate(config, args)
        elif args.command == "verify":
            verify(config, args)
        elif args.command == "run":
            run_experiment(config, args)
        elif args.command == "off":
            benches = [b for b in config["benches"] if args.lamp is None or b["lamp_id"] == args.lamp]
            if not args.live:
                print("DRY RUN: would request all-zero PWM on", [b["bench"] for b in benches])
            else:
                controller = Controller(config, ROOT / "results/manual-off-events.jsonl")
                with controller_lock():
                    if not controller.off_all(benches):
                        raise RuntimeError("At least one off command was not confirmed")
    except KeyboardInterrupt:
        parser.exit(130, "Stopped. Review off confirmations; unreachable lamps may remain on.\n")
    except (ValueError, RuntimeError, OSError, KeyError, EOFError) as error:
        parser.exit(1, f"Error: {error}\n")


if __name__ == "__main__":
    main()

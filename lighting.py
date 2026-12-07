"""Calibration calculations and timing for the fixed-spectrum LED experiment.

Only measured data can produce a usable recipe. No optical measurements are
inferred from PWM readback. All photon flux values are in umol m^-2 s^-1.
"""

from datetime import datetime, timedelta, timezone
import itertools
import json
import math
from pathlib import Path
import random
import statistics

ROOT = Path(__file__).resolve().parent
CHANNELS = ("uv", "blue", "green", "red", "far_red", "white")
OFF = dict.fromkeys(CHANNELS, 0)
# Source: both attached protocols. Fractions describe channel PAR contributions.
TREATMENTS = {
    "S1": {"white": 1.0},
    "S2": {"red": 0.88, "blue": 0.12},
    "S3": {"red": 0.76, "blue": 0.24},
    "S4": {"red": 0.64, "blue": 0.36},
    "S5": {"red": 0.61, "blue": 0.24, "green": 0.15},
    "S6": {"red": 0.76, "blue": 0.24},
}


def finite_number(value, name: str, minimum: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number")
    if not math.isfinite(value) or value < minimum:
        raise ValueError(f"{name} must be finite and >= {minimum}")
    return float(value)


def validate_levels(levels: dict) -> None:
    if set(levels) != set(CHANNELS):
        raise ValueError("Provide exactly the six named channels")
    if any(type(value) is not int or not 0 <= value <= 100 for value in levels.values()):
        raise ValueError("PWM levels must be whole percentages 0..100")
    if levels["uv"] != 0 or sum(levels.values()) >= 300:
        raise ValueError("Phase I requires UV-A off and total PWM strictly below 300")


def load_config(path: Path) -> dict:
    config = json.loads(path.read_text())
    # This runner intentionally implements Phase I, not an arbitrary controller.
    for key, expected in (("duration_days", 14), ("light_hours", 16), ("target_par", 175.0),
                          ("far_red_ratio", 0.05)):
        if config.get(key) != expected:
            raise ValueError(f"Phase I requires {key}={expected}; revise the protocol before changing it")
    if type(config["duration_days"]) is not int:
        raise ValueError("duration_days must be the integer 14")
    if config.get("crop") not in ("cucumber", "watermelon"):
        raise ValueError("Choose one crop: cucumber or watermelon")
    if type(config.get("rotation_seed")) is not int:
        raise ValueError("rotation_seed must be an integer")
    if type(config.get("grid_points")) is not int or config["grid_points"] < 3:
        raise ValueError("Use at least three equal-area grid points; the proposed default is nine")
    for key in ("warmup_seconds", "poll_seconds", "max_clock_gap_seconds", "max_transition_delay_seconds"):
        finite_number(config[key], key, 1)
    if config["max_clock_gap_seconds"] <= config["poll_seconds"]:
        raise ValueError("max_clock_gap_seconds must exceed poll_seconds")
    for key in ("par_relative", "fraction_absolute", "far_red_relative", "spatial_cv", "additivity_relative"):
        value = finite_number(config["tolerances"][key], key)
        if not 0 < value < 1:
            raise ValueError(f"{key} must be between 0 and 1")
    for key in ("dark_par_max", "dark_far_red_max", "far_red_par_leak_max"):
        finite_number(config["tolerances"][key], key)
    for key in ("tolerances_reviewed", "independent_benches_verified"):
        if type(config.get(key)) is not bool:
            raise ValueError(f"{key} must be true or false")
    points = config["calibration_percentages"]
    if not isinstance(points, list) or not points or any(type(n) is not int or not 1 <= n <= 100 for n in points):
        raise ValueError("calibration_percentages must contain integers 1..100")
    if len(set(points)) != len(points):
        raise ValueError("calibration_percentages must not repeat a setting")
    benches = config["benches"]
    if (len(benches) != 6 or any(type(b["lamp_id"]) is not int for b in benches)
            or {b["lamp_id"] for b in benches} != set(range(1, 7))):
        raise ValueError("Define six benches with distinct local lamp IDs 1..6")
    if len({b["bench"] for b in benches}) != 6:
        raise ValueError("Bench labels must be distinct")
    for key in ("serial", "address"):
        assigned = [b[key] for b in benches if b[key] is not None]
        if len(assigned) != len(set(assigned)):
            raise ValueError(f"Duplicate configured {key}")
    for name in ("experiment_name", "calibration_session"):
        value = config[name]
        if not value or any(not (c.isascii() and (c.isalnum() or c in "_-")) for c in value):
            raise ValueError(f"{name} must use letters, digits, underscores or hyphens")
    return config


def require_bench(bench: dict) -> None:
    for key, maximum in (("serial", 0xFFFFFFFF), ("address", 247)):
        if type(bench[key]) is not int or not 1 <= bench[key] <= maximum:
            raise ValueError(f"{bench['bench']}: enter the verified {key}, not a guessed value")
    finite_number(bench["height_cm"], f"{bench['bench']} height_cm", 0.1)


def calibration_context(config: dict, bench: dict) -> dict:
    """Changing geometry or fixture identity requires a new calibration session."""
    return {key: bench[key] for key in ("bench", "lamp_id", "serial", "address", "height_cm")} | {
        key: config[key] for key in ("calibration_session", "meter_details", "geometry_notes", "grid_points")}


def calibration_path(config: dict, bench: dict) -> Path:
    return ROOT / "results" / "calibration" / config["calibration_session"] / f"lamp_{bench['lamp_id']}.json"


def load_calibration(config: dict, bench: dict) -> dict:
    path = calibration_path(config, bench)
    if not path.exists():
        return {"context": calibration_context(config, bench), "dark": None, "points": {}, "recipes": {}}
    data = json.loads(path.read_text())
    if data.get("context") != calibration_context(config, bench):
        raise ValueError(f"{bench['bench']}: calibration context changed; use a new calibration_session")
    return data


def measurement_stats(measurement: dict, config: dict) -> dict:
    for field in ("par_grid", "far_red_grid"):
        values = measurement[field]
        if len(values) != config["grid_points"]:
            raise ValueError(f"{field}: expected {config['grid_points']} grid readings")
        for value in values:
            finite_number(value, field)
    par = statistics.mean(measurement["par_grid"])
    far_red = statistics.mean(measurement["far_red_grid"])
    power = finite_number(measurement["power_w"], "whole-fixture power_w")
    return {"par": par, "far_red": far_red, "power_w": power,
            "par_cv": statistics.pstdev(measurement["par_grid"]) / par if par else 0.0,
            "par_min": min(measurement["par_grid"]), "par_max": max(measurement["par_grid"]),
            "total_400_750": par + far_red}


def check_dark(data: dict, config: dict) -> dict:
    if not data.get("dark"):
        raise ValueError("Measure all-off first: calibrate --channel off")
    if data["dark"].get("levels") != OFF:
        raise ValueError("The background measurement must have all six channels off")
    stats = measurement_stats(data["dark"], config)
    limits = config["tolerances"]
    if max(data["dark"]["par_grid"]) > limits["dark_par_max"] or max(data["dark"]["far_red_grid"]) > limits["dark_far_red_max"]:
        raise ValueError("Dark readings exceed the proposed limits; investigate ambient light or spill")
    return stats


def channel_curve(data: dict, channel: str, config: dict) -> list[dict]:
    """Interpolate only within measured positive PWM levels, never through off."""
    dark = check_dark(data, config)
    points = []
    for percent, measurement in sorted(data["points"].get(channel, {}).items(), key=lambda pair: int(pair[0])):
        if not 1 <= int(percent) <= 100 or str(int(percent)) != percent:
            raise ValueError("Calibration PWM keys must be whole percentages 1..100")
        if measurement.get("levels") != OFF | {channel: int(percent)}:
            raise ValueError("Calibration measurement does not match the named channel/PWM")
        stats = measurement_stats(measurement, config)
        points.append({"percent": int(percent), "par": max(0, stats["par"] - dark["par"]),
                       "far_red": max(0, stats["far_red"] - dark["far_red"])})
    if len(points) < 2:
        raise ValueError(f"Measure at least two positive {channel} PWM levels")
    metric = "far_red" if channel == "far_red" else "par"
    if points[0][metric] <= 0 or any(b[metric] <= a[metric] for a, b in zip(points, points[1:])):
        raise ValueError(f"{channel} response must increase across measured levels; check noise or saturation")
    candidates = []
    for percent in range(points[0]["percent"], points[-1]["percent"] + 1):
        for low, high in zip(points, points[1:]):
            if low["percent"] <= percent <= high["percent"]:
                weight = (percent - low["percent"]) / (high["percent"] - low["percent"])
                candidates.append({"percent": percent, **{
                    name: low[name] + weight * (high[name] - low[name]) for name in ("par", "far_red")}})
                break
    return candidates


def propose_recipe(data: dict, treatment: str, config: dict) -> dict:
    """Suggest integer PWM from measured channel curves; verification is separate.

    Enumerate the nearest five settings per active channel, then compare their
    combinations. This is a small candidate search, not a proof of feasibility.
    """
    dark = check_dark(data, config)
    fractions = TREATMENTS[treatment]
    target = config["target_par"]
    active = list(fractions) + (["far_red"] if treatment == "S6" else [])
    options = []
    for channel in active:
        metric = "far_red" if channel == "far_red" else "par"
        wanted = target * (config["far_red_ratio"] if channel == "far_red" else fractions[channel])
        curve = channel_curve(data, channel, config)
        options.append(sorted(curve, key=lambda point: abs(point[metric] - wanted))[:5])
    best = None
    for combination in itertools.product(*options):
        levels = OFF | {channel: point["percent"] for channel, point in zip(active, combination)}
        if sum(levels.values()) >= 300:
            continue
        photons = dict(zip(active, combination))
        visible = sum(photons[channel]["par"] for channel in fractions)
        if visible <= 0:
            continue
        par = dark["par"] + sum(point["par"] for point in combination)
        ratio_error = sum((photons[channel]["par"] / visible - fraction) ** 2
                          for channel, fraction in fractions.items())
        fr = photons.get("far_red", {}).get("far_red", 0.0)
        score = ((par - target) / target) ** 2 + ratio_error
        if treatment == "S6":
            score += ((fr - target * config["far_red_ratio"]) / target) ** 2
        if best is None or score < best[0]:
            best = (score, {"levels": levels, "predicted_par": par,
                           "predicted_fractions": {c: photons[c]["par"] / visible for c in fractions},
                           "predicted_far_red_supplement": fr})
    if best is None:
        raise ValueError("No candidate within the PWM sum limit; expand measurements or revise geometry")
    return best[1]


def assess_recipe(record: dict, dark_measurement: dict, treatment: str, config: dict) -> dict:
    """Recompute acceptance from recorded measurements, rather than trusting a flag."""
    levels = record["levels"]
    validate_levels(levels)
    fractions = TREATMENTS[treatment]
    active = set(fractions) | ({"far_red"} if treatment == "S6" else set())
    if {channel for channel, level in levels.items() if level} != active:
        raise ValueError(f"{treatment}: wrong active channels")
    if set(record["individual"]) != active:
        raise ValueError("Verify each active channel separately at its final PWM")
    if record["combined"].get("levels") != levels:
        raise ValueError("Combined measurement PWM differs from the stored recipe")
    for channel in active:
        if record["individual"][channel].get("levels") != OFF | {channel: levels[channel]}:
            raise ValueError("Individual measurement PWM differs from the stored recipe")
    dark = measurement_stats(dark_measurement, config)
    combined = measurement_stats(record["combined"], config)
    measurements = {channel: measurement_stats(value, config) for channel, value in record["individual"].items()}
    contributions = {channel: max(0, value["par"] - dark["par"]) for channel, value in measurements.items()}
    visible = sum(contributions[c] for c in fractions)
    actual_fractions = {channel: contributions[channel] / visible if visible else 0 for channel in fractions}
    fr = max(0, measurements.get("far_red", {}).get("far_red", dark["far_red"]) - dark["far_red"])
    limits, target = config["tolerances"], config["target_par"]
    failures = []
    if abs(combined["par"] - target) > target * limits["par_relative"]:
        failures.append("combined PAR mean outside tolerance")
    if combined["par_cv"] > limits["spatial_cv"]:
        failures.append("PAR spatial coefficient of variation exceeds tolerance")
    if any(abs(actual_fractions[c] - fraction) > limits["fraction_absolute"] for c, fraction in fractions.items()):
        failures.append("measured channel photon fractions outside tolerance")
    if abs(combined["par"] - dark["par"] - sum(contributions.values())) > target * limits["additivity_relative"]:
        failures.append("individual-channel sum disagrees with combined PAR")
    if treatment == "S6":
        fr_target = target * config["far_red_ratio"]
        if abs(fr - fr_target) > fr_target * limits["far_red_relative"]:
            failures.append("far-red supplement outside tolerance")
        if contributions["far_red"] > limits["far_red_par_leak_max"]:
            failures.append("far-red channel contributes material PAR; review the treatment definition")
    if record.get("spectrum_checked") is not True:
        failures.append("spectral measurement/channel attribution has not been confirmed")
    return {"accepted": not failures, "failures": failures, "measured": combined,
            "channel_par": contributions, "fractions": actual_fractions, "far_red_supplement": fr}


def verified_recipe(data: dict, treatment: str, config: dict) -> dict:
    check_dark(data, config)
    if treatment not in data["recipes"]:
        raise ValueError(f"{treatment}: no verified recipe recorded")
    record = data["recipes"][treatment]
    assessment = assess_recipe(record, data["dark"], treatment, config)
    if not assessment["accepted"]:
        raise ValueError(f"{treatment}: " + "; ".join(assessment["failures"]))
    return {"levels": record["levels"], "assessment": assessment,
            "verified_at": record["at"], "dark": measurement_stats(data["dark"], config)}


def assignments(config: dict, cycle: int) -> list[tuple[dict, str]]:
    if not 1 <= cycle <= 6:
        raise ValueError("cycle must be 1..6 within a balanced rotation")
    order = list(TREATMENTS)
    random.Random(config["rotation_seed"]).shuffle(order)
    return [(bench, order[(index + cycle - 1) % 6]) for index, bench in enumerate(config["benches"])]


def parse_start(text: str) -> datetime:
    start = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if start.tzinfo is None or start.utcoffset() is None:
        raise ValueError("Start must include a UTC offset, for example 2026-11-10T06:00:00-05:00")
    return start.astimezone(timezone.utc)


def schedule_events(start: datetime, config: dict) -> list[tuple[datetime, bool, int]]:
    """Exactly fourteen 16-hour periods separated by 8-hour dark periods.

    Use elapsed UTC time so daylight-saving changes cannot stretch a photoperiod.
    """
    events = []
    for day in range(config["duration_days"]):
        on = start + timedelta(days=day)
        events.extend(((on, True, day + 1), (on + timedelta(hours=config["light_hours"]), False, day + 1)))
    return events


def scheduled_state(now: datetime, start: datetime, config: dict) -> tuple[bool, int]:
    elapsed = (now - start).total_seconds()
    if elapsed < 0:
        return False, 0
    day = int(elapsed // 86400) + 1
    if day > config["duration_days"]:
        return False, config["duration_days"] + 1
    return elapsed % 86400 < config["light_hours"] * 3600, day

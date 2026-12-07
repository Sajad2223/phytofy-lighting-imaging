"""Capture an OV5640 or OV3660 AE bracket over HTTP and make an exposure-fused PNG.

This is a display image, not calibrated radiance or a replacement for the source
JPEGs in quantitative plant measurements. Keep the camera and plants stationary.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from urllib.request import urlopen
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LEVELS = (-4, -2, 0)  # Sensor AE target levels, NOT EV stops.


def parse_levels(value: str) -> list[int]:
    """Require at least three distinct AE target levels."""
    try:
        levels = [int(item.strip()) for item in value.split(",")]
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Use comma-separated integers, e.g. -4,-2,0") from exc
    if len(levels) < 3 or len(levels) > 7 or len(set(levels)) != len(levels):
        raise argparse.ArgumentTypeError("Use 3–7 distinct AE levels")
    if any(level < -5 or level > 5 for level in levels):
        raise argparse.ArgumentTypeError("Each AE level must be -5..5")
    return levels


def image_statistics(image, np) -> dict:
    """Record near-clipping in any color channel and a simple brightness proxy."""
    return {
        "highlight_percent": float(100 * np.mean(np.max(image, axis=2) >= 250)),
        "mean_channel_value": float(np.mean(image)),
    }


def fuse_images(images, cv2, np):
    """Combine matching, stationary frames with Mertens exposure fusion."""
    if len(images) < 3 or any(image is None for image in images):
        raise ValueError("Need at least three decoded images")
    if any(image.shape != images[0].shape for image in images):
        raise ValueError("Bracket dimensions changed; no merge was saved")
    # Exposure weights are explicitly nonzero; no artificial color enhancement.
    fused = cv2.createMergeMertens(1.0, 1.0, 1.0).process(images)
    if not np.isfinite(fused).all():
        raise ValueError("Fusion returned invalid pixel values")
    return np.rint(np.clip(fused, 0, 1) * 255).astype(np.uint8)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True, help="ESP32 IP or HTTP base URL")
    parser.add_argument("--levels", type=parse_levels, default=list(DEFAULT_LEVELS),
                        help="AE targets, not EV; use --levels=-4,-2,0")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "results/camera/hdr")
    parser.add_argument("--timeout", type=float, default=60)
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    try:
        import cv2
        import numpy as np
    except ImportError:
        print("Install optional HDR dependencies: python -m pip install -r "
              "camera_firmware/requirements-hdr.txt", file=sys.stderr)
        return 2
    base = args.host.rstrip("/")
    if "://" not in base:
        base = "http://" + base
    try:
        with urlopen(base + "/status", timeout=args.timeout) as response:
            status = json.load(response)
        if status.get("sensor") not in ("OV3660", "OV5640") or not status.get("http_ae_override"):
            raise ValueError("Upload the exposure-balancing firmware to a ready OV5640 or OV3660 first")
        folder = args.out_dir / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
        folder.mkdir(parents=True, exist_ok=False)
        report = {"method": "Mertens exposure fusion (not radiometric HDR)",
                  "camera": status, "levels_are_ev": False, "frames": [],
                  "alignment": "none; stationary scene required"}
        images = []
        for level in args.levels:
            print(f"Capturing AE target {level} ...", flush=True)
            with urlopen(base + "/jpg?" + urlencode({"ae": level}), timeout=args.timeout) as response:
                jpeg = response.read()
                actual = response.headers.get("X-AE-Level")
                mode = response.headers.get("X-Exposure-Mode")
                metered = response.headers.get("X-Highlight-Percent")
            if actual != str(level) or mode != "ae_override":
                raise ValueError("Camera did not confirm the requested AE override")
            if not jpeg.startswith(b"\xff\xd8") or not jpeg.endswith(b"\xff\xd9"):
                raise ValueError("Incomplete JPEG received; no fusion performed")
            image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
            if image is None or image.shape[:2] != (status["height"], status["width"]):
                raise ValueError("JPEG could not be decoded at the expected dimensions")
            filename = f"ae_{level:+d}.jpg"
            (folder / filename).write_bytes(jpeg)
            images.append(image)
            record = {"file": filename, "ae_level": level, "bytes": len(jpeg),
                      "camera_highlight_percent": float(metered),
                      **image_statistics(image, np)}
            report["frames"].append(record)
            # Preserve acquisition evidence even if a later request fails.
            (folder / "metadata.json").write_text(json.dumps(report, indent=2) + "\n")
        means = [frame["mean_channel_value"] for frame in report["frames"]]
        if max(means) - min(means) < 3:
            raise ValueError("Bracket brightness barely changed; originals saved, fusion skipped")
        fused = fuse_images(images, cv2, np)
        path = folder / "exposure_fused.png"
        if not cv2.imwrite(str(path), fused):
            raise OSError("Could not save fused image")
        report["output"] = {"file": path.name, **image_statistics(fused, np)}
        (folder / "metadata.json").write_text(json.dumps(report, indent=2) + "\n")
        print(f"Saved {path.resolve()}\nOriginal JPEGs and settings are in the same folder.")
        return 0
    except (OSError, ValueError, KeyError, cv2.error) as exc:
        print(f"Capture/fusion failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Compatibility entry point for the project CLI. Copy Cam.py alone to the Pi."""
if __package__:
    from .Cam import *
else:
    from Cam import *

# The original workspace entry point used cloud discovery by default.
from_cam_main = main
from_cam_parse_args = parse_args
CONFIG = {**CONFIG, "mqtt_broker": "auto"}


def parse_args():
    return from_cam_parse_args(CONFIG)


def main() -> int:
    return from_cam_main(CONFIG)


if __name__ == "__main__":
    raise SystemExit(main())

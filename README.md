# PHYTOFY Lighting and Imaging

Control six-channel PHYTOFY lamps from an ESP32, prepare measured lighting recipes and capture greenhouse photographs with a separate XIAO ESP32-S3 camera. Python tools provide experiment planning, calibration records and MQTT image reception.

## Getting started

Python 3.10+ on macOS/Linux for experiment tools. PlatformIO for firmware. Camera reception needs paho-mqtt; optional HDR fusion needs NumPy and OpenCV. Detailed dependencies are in camera_firmware/requirements.txt.

Run from the repository root:

```sh
python experiment.py plan --cycle 1
```

## Project structure

`experiment.py`, `lighting.py` and `experiment_config.json` define the lighting workflow. `phytofy_esp32/` contains lamp firmware. `camera_firmware/` contains separate camera firmware and the Python receiver. `EXPERIMENT.md` documents calibration and the experiment procedure.

## Configuration

Planning runs offline by default. Configure fixture identities and measured recipes in `experiment_config.json`; use `EXPERIMENT.md` for the experiment procedure. Copy the documented example secret headers to local files before building device firmware.

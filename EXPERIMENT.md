# LED calibration and the first cucumber experiment

The working ESP32 controller is the foundation for this stage. **No firmware
upload is needed for the new Python tools.** Keep the current wiring, 921600/8N1,
commissioned fixtures, and full `esp32dev` firmware. The PlatformIO default is
still the separate `connection_test` diagnostic; do not upload that diagnostic
over the running experiment controller.

The added code implements **calibration and Phase I**, which you confirmed as the
next step. It does not implement cameras, image analysis, plant-growth models,
MHE, or MPC. Those later phases need experimental data that do not exist yet.
The scripts have been tested offline; no command was sent to your real lamps
during development.

## Refined request

Review the updated project and the related forked chat, preserve the working
PHYTOFY control interface, and implement the LED portion of the attached
experiment protocols. Provide guided optical/power calibration, verified recipes,
a reproducible 14-day six-bench schedule, readback checks, logs, and operating
instructions. Separate experimental targets from driver percentages and measured
results from estimates. Include dry runs and failure handling. Exclude camera work
and update PROJECT_STATE.md.

## What the two documents require

The detailed [cucumber protocol](</Users/sajadahmadi/Downloads/Cucumber_Spectral_Lighting_Control_Protocol (2).pdf>)
uses the same Phase I treatments as the three-page [original experiment plan](</Users/sajadahmadi/Downloads/Experiment with Dr. Adelberg (1).pdf>).
Relevant locations are detailed-protocol PDF pages 3–4, 8–10, and original-plan
pages 1 and 3. Their common LED requirements are:

- One crop and one cultivar per experiment; the supplied configuration selects
  cucumber. Watermelon can be a separate experiment, not mixed among these six
  treatment units.
- Six independently illuminated benches, 14 days, 16 hours light and 8 hours
  darkness per day, mean canopy PAR PPFD of 175 µmol/m²/s.
- Target PAR DLI: `175 × 16 × 3600 / 1,000,000 = 10.08 mol/m²/day`;
  fourteen ideal light periods total 224 hours and 141.12 mol/m².
- UV-A off in every Phase I recipe.
- Measure spatial light distribution, spectral output, and electricity use.
  Repeat with fresh plants and rotate spectra among physical benches.

| Treatment | Target channel PAR contributions, µmol/m²/s | Far-red supplement, 700–750 nm |
|---|---|---|
| S1 | White 175 | No far-red channel |
| S2 | Hyper Red 154; Blue 21 | No far-red channel |
| S3 | Hyper Red 133; Blue 42 | No far-red channel |
| S4 | Hyper Red 112; Blue 63 | No far-red channel |
| S5 | Hyper Red 106.75; Blue 42; Green 26.25 | No far-red channel |
| S6 | Hyper Red 133; Blue 42 | Proposed 8.75 µmol/m²/s in addition to PAR |

**These numbers are not PWM settings.** For example, S2 does not mean red PWM
88 and blue PWM 12. Each lamp needs measured settings that produce the intended
photon contributions at the actual canopy plane.

S1 uses the white channel alone; white itself contains multiple wavelengths.
“No far-red channel” does not mean that a white or red spectrum contains no
photons above 700 nm. The workflow records total 700–750 nm output for every
mixture and separately measures the S6 far-red-channel supplement. A substantial
PAR tail from the far-red channel triggers a review of the treatment definition.

The detailed protocol's fractions are **channel contributions**, not arbitrary
blue/green/red wavelength-bin percentages. Individual-channel measurements at
the final settings support that attribution; combined-spectrum measurements
check total light and unwanted output. A PAR meter alone cannot verify spectrum
or the 700–750 nm supplement.

## Files and requirements

| File | Purpose |
|---|---|
| `experiment.py` | Entry point: calibration, recipe verification, plan, run, off, report |
| `lighting.py` | Measurement checks, small candidate search, bench rotation, timing |
| `experiment_config.json` | Editable metadata, fixture identities, geometry and tolerances |
| `example.py` | Existing HTTP client reused by the new tools; unchanged |
| `tests/test_experiment.py` | Offline experiment checks with explicitly synthetic measurements |

Use Python **3.10+ on macOS or Linux**. All dependencies are in the standard
library; no pip installation is required. The process lock uses `fcntl`, so this
version does not run under native Windows Python. Run commands from this project
folder. Measurements and run logs are created under `results/`; temporary files
stay under `tmp/`.

## 1. Fill the setup information

Edit `experiment_config.json`:

1. Confirm `host` against the running ESP32's current IP. It is initially the
   address reported in the forked chat, `http://10.121.34.186`.
2. Fill cultivar, seed lot, operator, meter model/calibration details, and geometry
   notes. Describe tray area, grid locations, lamp orientation, and bench shielding.
3. Set each lamp-to-canopy `height_cm`. This is distance to the measurement plane,
   not lamp height above the floor.
4. Enter each fixture's verified serial and assigned address. Only lamp 1's
   serial **233003** and address **1** are carried over from the successful
   commissioning report. The other five identities are intentionally unset.
5. Keep the six bench labels associated with fixed physical positions. Bench 1
   and local lamp ID 1 need not be called “treatment 1”: treatments rotate.
6. Set the optional `PHYTOFY_API_KEY` environment variable if the current ESP32
   uses it. Credentials are not written into run manifests.

The experiment scripts **never discover or reassign addresses automatically**.
Use the existing commissioning commands when needed. For the already identified
first fixture, after an ESP32 restart:

```sh
python3 example.py --host 10.121.34.186 --commission --lamp 1 --serial 233003 --address 1
```

Use actual discovered serials and deliberately chosen unique addresses for the
other fixtures. Do not copy lamp 1's identity into their entries. Commissioning
bindings are stored in ESP32 RAM and disappear after reset. The new scripts check
the expected serial/address before writes and stop if bindings change.

Preview the first cycle now, even before measurements exist:

```sh
python3 experiment.py plan --cycle 1
```

With the supplied random seed, the first-cycle order is B1=S1, B2=S6, B3=S5,
B4=S2, B5=S4, B6=S3. Cycles 2–6 rotate this ordering so each treatment visits
every bench once. Changing the seed changes the initial randomized order. Record
the seed before planting and keep it fixed across the six-cycle rotation.
The commissioning/pilot run need not be treated as a formal experimental cycle.

## 2. Prepare the measurement bench

Use a suitable, calibrated instrument for canopy spectral photon flux, including
400–700 nm PAR and 700–750 nm far red, plus an AC watt/energy meter for each
fixture or a documented method to measure them independently. If the optical
instrument exports radiometric W/m²/nm, convert with the instrument's documented
photon-flux workflow before entering values; do not enter those radiometric units
into this program. A lux meter, phone camera, or PWM readback is not a substitute.

The proposed grid is nine equal-area points across the planted area:

```text
1   2   3
4   5   6
7   8   9
```

Measure at the same numbered positions and canopy height each time. The code
uses the arithmetic mean, appropriate to equal-area sampling. Use partitions and
an appropriate layout to prevent one bench's spectrum contaminating another.
Verify this with neighboring fixtures in their intended operating conditions;
record any spill or edge gradients. Maintain geometry throughout each cycle.

`warmup_seconds=60` is a **software starting wait**, not a validated stabilization
time. Wait longer whenever the instrument shows drift. Measure actual AC input
power of the whole fixture with its original supply, including standby power
during the all-off measurement. Do not sum single-channel watt readings to predict
mixture watts; those readings each include shared driver losses.

Use the lamp's documented environmental limits. The detailed protocol cites
35 °C as a maximum fixture ambient limit, not as a cucumber temperature target.
This project has no temperature sensor input and cannot enforce that limit.

## 3. Measure all-off, then individual channels

Commands without `--live` only display what would happen and make no HTTP request.
Start with this preview:

```sh
python3 experiment.py calibrate --lamp 1 --channel off
```

When the measurement equipment and bench are ready, request all-off and record
the background/standby readings:

```sh
python3 experiment.py calibrate --lamp 1 --channel off --live
```

The prompts request nine PAR readings, nine 700–750 nm readings, and one
whole-fixture watt reading. Enter real measurements in the printed units. Never
enter zero to mean “not measured.” A zero is an actual reported measurement.

Next measure individual active channels. A command without `--percent` walks
through the configured list **10, 25, 50, 75, 100%**, pausing for measurements:

```sh
python3 experiment.py calibrate --lamp 1 --channel white --live
python3 experiment.py calibrate --lamp 1 --channel blue --live
python3 experiment.py calibrate --lamp 1 --channel red --live
python3 experiment.py calibrate --lamp 1 --channel green --live
python3 experiment.py calibrate --lamp 1 --channel far_red --live
```

For the first bench's first-cycle white treatment, only white is needed initially.
Calibrate the other channels when testing those recipes or preparing later cycles.
Repeat the needed measurements for each physical lamp; do not assume identical
responses across fixtures.

Each step sends one explicit setting, requires matching PWM readback, waits for
stabilization, records the readings, and checks readback again. On completion or
Ctrl+C the script requests off. Confirm the printed off result. Use a single
point when refining a curve:

```sh
python3 experiment.py calibrate --lamp 1 --channel blue --percent 15 --live
```

The default does not assume that 1–9% is feasible. You may measure those integer
settings explicitly if needed. Candidate calculations never interpolate between
off and the lowest measured positive setting, and never extrapolate above/below
the measured range. A non-increasing measured response is rejected for review.

Data are stored in `results/calibration/initial_geometry/lamp_1.json` and analogous
files. The accompanying `events.jsonl` retains raw measurement history. Existing
points require `--replace` to overwrite. Replacing all-off clears the active
channel curves; any new channel measurement invalidates that lamp's accepted
recipes until they are verified again. Finish channel measurements before final
recipe verification. For a different height, tray layout, meter, or fixture,
choose a new `calibration_session` instead of silently reusing old data.

## 4. Calculate and verify each treatment

Ask for a candidate using the measured curves:

```sh
python3 experiment.py verify --lamp 1 --treatment S1
```

This is an offline calculation. It uses piecewise-linear interpolation and a
small search near the requested channel contributions, restricted to integer
PWM, UV-A zero, and the protocol's combined PWM sum **strictly below 300**.
The displayed optical quantities are predictions. A candidate is not accepted
as a measured recipe just because the calculation finishes, and the small search
is not proof that a difficult treatment is physically impossible.

Then verify the candidate on the bench:

```sh
python3 experiment.py verify --lamp 1 --treatment S1 --live
```

For a mixture, verification measures each active channel separately at its final
PWM and then measures the full mixture. It checks total PAR, photon fractions,
spatial uniformity, and whether summed individual PAR agrees with the combined
measurement. S6 additionally checks its far-red supplement and PAR leakage.
You must confirm spectral identity and unwanted-output checks from an actual
spectral measurement. One-channel S1 reuses its individual measurement as the
combined measurement. The program requests off when verification finishes.

You can supply a manually refined candidate using `--levels` followed by six
integers in the existing order **UV-A, Blue, Green, Hyper Red, Far Red, White**.
Those settings still require the same optical verification. Do not use the
photon-target table as those six integers. Use `--replace` to repeat verification
of a stored treatment; every verification is retained in the event log.

For cycle 1 with the supplied seed, obtain accepted records for:

```text
lamp 1 / S1     lamp 2 / S6     lamp 3 / S5
lamp 4 / S2     lamp 5 / S4     lamp 6 / S3
```

For a full six-cycle rotation, eventually verify all six treatments at every
physical bench. Re-check measurements if the geometry or operating environment
changes. If the lamp cannot achieve a treatment, adjust the physical setup and
recalibrate or revise the experimental design before planting; do not silently
substitute another spectrum or intensity.

### Proposed acceptance criteria: review before use

The PDFs set targets but do not supply numerical measurement tolerances. The
following are **editable engineering proposals**, not literature-derived rules
or established biological equivalence margins:

| Check | Initial setting |
|---|---|
| Combined PAR mean | Within 5% of 175 |
| Each channel PAR fraction | Within 0.02 absolute, i.e. two percentage points |
| S6 far-red-channel supplement | Within 10% of 8.75 |
| PAR spatial coefficient of variation | At most 0.10, using population SD / mean |
| Individual-channel sum vs combined PAR | Difference at most 5% of target PAR |
| Dark measurement at every grid point | PAR at most 1.0; 700–750 nm at most 0.5 µmol/m²/s |
| S6 far-red channel's PAR leakage | At most 1.0 µmol/m²/s before treatment review |

Review and, where appropriate, tighten these with Dr. Adelberg and the instrument
uncertainty in mind. Two benches at opposite edges of a ±5% range are not exactly
intensity-matched. Report the actual measured values. Spatial CV alone does not
prove spectral uniformity; inspect and retain the spectral maps as well.

Only after review set `tolerances_reviewed=true`. After physically checking
isolation/spill, set `independent_benches_verified=true`. These flags record your
review; they are not measurements made by the software. Missing calibration,
identity, cultivar, or required metadata still blocks a live plant run.

## 5. Simulate the entire 14-day schedule

The following is a **date example**; substitute the intended start and offset.
The dry run is fast and never contacts the ESP32, even if its firmware is live:

```sh
python3 experiment.py run --cycle 1 \
  --start '2026-11-10T06:00:00-05:00' --run-id preview_cycle1
```

It creates a manifest and 168 simulated bench transitions: 28 light/dark events
for each of six benches. Missing measured recipes appear as `null` PWM settings,
not fabricated commands. The output directory is `results/experiments/preview_cycle1/`.
Existing run IDs are protected from accidental overwrite; use a different ID
for another preview.

Each 24-hour period contains exactly 16 hours of light and 8 hours of darkness.
Timing uses UTC elapsed time from the offset-qualified start. If a daylight-saving
change occurs, the local clock label may shift while the biological durations
stay constant. Day 0 is the baseline before the first lights-on. Logged day 1 is
the first 24-hour lighting period; the run ends at `start + 14 days`.

## 6. Start the supervised live run

Before planting/run start, confirm accepted measurements for the assigned
treatment at all six benches, correct metadata and identities, and the physical
absence of light spill. Keep only this controller process in charge; do not use
the interactive terminal or a second computer to change lamps during the run.
The process lock prevents another `experiment.py` instance on this Mac, but it
cannot block another application or a separate computer.

On macOS, run with sleep prevention; replace the example date with a future time
at least several minutes away and choose a new run ID:

```sh
caffeinate -i python3 experiment.py run --cycle 1 \
  --start '2026-11-10T06:00:00-05:00' --run-id cucumber_cycle1 --live
```

For a planned start in the future, the runner first requests darkness. It applies
the six measured recipes at lights-on and zeros at lights-off. Commands are
sequential and their actual confirmations are timestamped; the six fixtures do
not switch atomically. The default group-transition tolerance is 30 seconds.
Adjust it only after measuring actual bus/network timing and deciding how much
stagger is acceptable for the experiment.

Between transitions, the default 30-second polling checks fresh lamp readback
and controller bindings. Polling records settings without repeatedly rewriting
unchanged levels. A mismatch, failed communication, missed transition, or a
clock/execution gap over 90 seconds stops the run and requests off. Uncertain
light writes are not automatically retried.

**This is a supervised computer-hosted scheduler.** The current ESP32 firmware
has no independent experiment clock or expiry timer. If the computer loses power,
is forcibly killed, or cannot reach the ESP32, the lamps may retain their last
settings. Software cannot guarantee an off command over a broken link. Keep
the computer awake and powered, monitor the run, and provide an independently
validated power/timer arrangement before treating this as unattended equipment.
`caffeinate` prevents idle sleep; it does not solve power loss or every lid/sleep
condition. No new firmware watchdog or lamp-internal schedule is claimed here.

### Stop and recovery

- **Ctrl+C:** requests off on every experiment fixture and reports each outcome.
  Ordinary SIGTERM/SIGHUP also use cleanup. Allow requests to finish; existing
  controller calls can wait up to 60 seconds. A second forceful interruption,
  SIGKILL, power loss, or network loss can prevent cleanup.
- **Explicit off:** use `python3 experiment.py off --live`, or add `--lamp 1`
  for one fixture. First stop the running scheduler; the process lock blocks a
  competing command from this program. Off is sent only after identity checks.
  An unconfirmed off requires inspecting the physical lamp.
- **ESP32 reset:** bindings are gone. Restore them explicitly using the existing
  commissioning commands, then inspect output and the recorded interruption.
- **Resume:** use the same config, start, cycle, run ID, and calibration, adding
  `--resume --live`. The saved snapshot must match exactly. The runner applies
  only the current phase; it never replays missed light periods or adds light to
  compensate for a gap. Record the interruption as an experimental deviation.
  A scientifically compromised cycle may need new plants and a new run instead.

```sh
# Example only: use the exact original start and run ID.
caffeinate -i python3 experiment.py run --cycle 1 \
  --start '2026-11-10T06:00:00-05:00' --run-id cucumber_cycle1 --resume --live
```

## 7. Logs, dose, power, and daily checks

Every live run saves `manifest.json` with its configuration, assigned treatments,
measured recipes, and a checksum. `events.jsonl` records command intentions,
responses, register checks, transitions, interruptions, and off confirmations.
It does not contain your API key. Keep these files with instrument spectral/grid
exports, energy-meter readings, plant IDs, and experimental notes.

```sh
python3 experiment.py report results/experiments/cucumber_cycle1
```

The report integrates static calibration values only between nearby confirmed
samples, assuming the settings held between those samples. It provides covered
seconds, unobserved gaps, estimated PAR dose, estimated kWh, and daily covered-time
totals. It excludes interruptions and never fills missing measurements with zero.
It does not claim complete coverage before the first sample or after the last.
An estimated daily dose from partial coverage is not a measured full-day DLI.

Use actual AC energy-meter readings for measured electricity use:

```text
fixture kWh = final meter reading - initial meter reading
kWh per acceptable transplant = fixture/cycle kWh / acceptable transplant count
```

When the acceptable count is zero, the ratio is undefined; report the numerator
and zero count. Include standby electricity and clearly define whether controller
and shared equipment energy are included. Keep S6 total 400–750 nm exposure
separate from 400–700 nm PAR; far red is not silently counted toward PAR DLI.

The LED workflow does not collect environmental sensors or plant outcomes:

| Time | Checks to perform and retain alongside the LED logs |
|---|---|
| Before start / Day 0 | Fixture/bench identities, cultivar/seed lot, plant IDs, accepted spectra/maps, canopy height, meter baselines, environmental and irrigation settings |
| Daily | Actual lights-on/off, spot-check canopy PPFD and lamp distance, inspect drift/spill, review missing-data/error logs and energy readings; keep temperature, moisture and irrigation comparable |
| Throughout | Record environmental sensors at the protocol's 1–5 min interval using the available logger; document any unavailable measurements |
| Day 7 | Manual true-leaf count, height, stem diameter; optional predeclared destructive subset |
| Day 14 | Final energy readings, manual morphology, root-plug/health classification and destructive subset; predeclare acceptability criteria rather than selecting them after seeing treatment results |
| Next cycle | Fresh plants, next balanced bench assignment, appropriate recipe verification and a new run ID |

The bench is the independent lighting unit. Seedlings within it are subsamples.
One six-bench cycle does not supply six independent replicates of each treatment.
The documents' image protocol remains separate and is not implemented here.

## Verification performed during development

Run the offline checks from the project root:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_controller.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_experiment.py
```

The existing protocol/firmware/client checks pass. New checks cover all six
spectra with explicitly fictional optical data, validation failures, unchanged
fixture identities, exact 14-day timing, six-cycle rotation, no-network dry runs,
measurement persistence, shutdown failures, sleep/clock gaps, changed snapshots,
resume without replay, and dose/energy units. All fictional measurements and
temporary outputs stay under `tmp/`; they are not delivered as usable calibration.

What remains to do physically: provide the five remaining fixture identities,
collect calibration/spectral/power data, review tolerances and isolation, and
select the actual start and cultivar. No optical settings have been invented.

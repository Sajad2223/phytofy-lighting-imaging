# XIAO Camera Enclosure — V1

Created in Autodesk Fusion on 2026-11-10 for the photographed XIAO ESP32S3 Sense
with OV3660 camera. The assembled model and five printable parts are in
`../results/camera_enclosure/`.

**This enclosure supports fit checks.** The twin heatsinks are measured; the complete
camera height, lens location, USB plug and antenna still need physical checking.
Do not interpret the simplified electronics in the model as manufacturer CAD.

## Refined design request

Design an editable Fusion enclosure for my Seeed XIAO ESP32S3 Sense camera,
preserving the assembly shown in my photographs. Accommodate two 10 × 10 × 10 mm
heatsinks side by side along the antenna-to-USB direction, an internally connected
USB-C plug, its cable, and the attached antenna. Hold the assembly securely without
pressing on its lens, ribbon cable, socket, or electrical contacts. Provide
ventilation, a removable camera cover, and convenient handheld use or attachment
under the roof of a photography box. Prepare separate parts for a Bambu Lab P1S,
with editable dimensions, practical clearances, and clear fit-test instructions.

## Files to use

- `XIAO_camera_test_box_v1.f3d`: editable native model, named components,
  sketches, dimensions, feature history, and 24 named user parameters.
- `shell.stl`, `front_cover.stl`, `carrier.stl`, `jaw_lower.stl`, `jaw_upper.stl`:
  print one of each. Units are millimetres. Files are already placed on Z=0;
  the cover is flipped so its outer face lies on the bed.
- Matching `.step` files: separate solid parts in assembly coordinates.
- `assembled.png`, `inside.png`: printable geometry previews.
- `assembled_with_reference.png`, `inside_with_reference.png`: previews including
  simplified electronics envelopes. These reference bodies are **not print parts**.
- `design_checks.json`, `mesh_checks.json`: actual geometry-check results.

The native archive was reopened successfully in Fusion. An imported local F3D may
show “Unsaved” until saved to a Fusion project; the local archive already exists.
Use the eye icons beside components to show/hide the cover and reference group.

## Layout and dimensions

| Item | Dimension or provision | Evidence |
|---|---|---|
| Main enclosure, assembled | 100 × 70 × 42.4 mm | Designed |
| Width including mounting ears | 116 mm | Designed |
| Shell cavity before internal features | 95.2 × 65.2 × 37.6 mm | Designed |
| Shell walls, back and cover | 2.4 mm | Designed |
| PCB footprint | 21 × 17.8 mm | Seeed nominal specification |
| Each heatsink | 10 × 10 × 10 mm | User confirmed |
| Combined heatsink envelope | 20 × 10 × 10 mm; long direction toward USB | User confirmed |
| Jaw gap before padding | 12 mm | Designed for two 1 mm pads |
| Jaw movement | About ±1.5 mm per jaw | Slot allowance; test with screws/washers |
| Camera opening | Ø28 mm | Designed; generous fit-check opening |
| Cover locating clearance | 0.3 mm per side | Proposed printing clearance |
| USB service notch | 14 mm wide, open to cover seam | Designed |
| USB plug envelope | 24 × 12 × 7 mm | Estimate, not measured |
| Space from estimated plug start to inner right wall | 46.6 mm | Designed |
| Antenna parking envelope | 15 × 34 mm | Estimate, not measured |
| Fin tips to estimated lens tip | 25 mm | Estimate; includes 10 mm heatsink |

The USB plug remains inside. Removing the cover allows connection without reaching
through a tight socket opening. The cable continues straight through the side
notch; a zip tie on the internal saddle reduces pull on the board connector.

The removable carrier supports the fin ends. Two padded, slotted jaws grip both
heatsinks along their sides. **Retention depends on the existing heatsink-to-board
bond.** Check that bond before relying on the holder, especially overhead. Do not
tighten the jaws enough to bend fins or detach either heatsink. If this bond is
loose, a measured PCB-edge retaining insert is needed instead.

## Suggested P1S print setup

Use the Bambu Studio P1S profile matching your installed nozzle. A starting point
for a 0.4 mm nozzle is PETG, 0.20 mm layers, four walls, five top/bottom layers,
and 20–25% gyroid infill. These are proposed settings, not a completed slicer or
printer test. Use the filament maker's temperature/profile settings.

Import the five STL files as **separate objects**, retaining their supplied print
orientations. Arrange them on the plate rather than importing as one assembly.
All five individually fit the P1S's 256 × 256 × 256 mm build volume. Inspect the
layer preview before printing. Supports should normally be unnecessary: side
vents bridge 3 mm, the tie tunnel bridges 5 mm, and nut pockets have short roofs.
If your PETG bridges poorly, tune bridging or add local support only where needed.

Print the carrier and two jaws first for a small fit test. Check the nut pockets,
screw fit, pad compression, and heatsink retention before printing the full shell.
The 2.6 mm M3 pilot and 3.4 mm clearance holes are nominal; printed hole size varies.

## Hardware and assembly

Suggested hardware, to be checked against actual fastener heads and tolerances:

- Four M3 × 10 mm pan/button-head screws for the cover, threading gently into plastic.
- Four M3 × 8 mm screws for the carrier, threading into the shell supports.
- Four M3 × 8 mm screws, four M3 hex nuts (5.5 mm across flats, about 2.4 mm thick),
  and four small M3 washers (up to 7 mm outside diameter) for the sliding jaws.
- Two nonconductive silicone strips, approximately 20 × 8 × 1 mm, for jaw padding.
- A small cable tie, no more than approximately 2.5 mm wide, for cable strain relief.
- Suitable roof screws or straps; fastener length depends on the test-box roof.

1. Remove burrs and check the holes with the electronics disconnected. Trial-fit
   nuts in the carrier's underside hex pockets. Do not force an oversized nut.
2. Put the four nuts in the underside pockets. Attach the jaws loosely with their
   four bolts and washers. Fit pads to the inner jaw faces, away from the PCB.
3. Fasten the carrier to the four shell supports. Keep the jaw fasteners loose.
4. Rest the fin tips on the carrier ribs. Centre both heatsinks between the pads.
   Slide the jaws inward until they hold the assembly with light compression,
   then tighten the jaw bolts. Nothing should press on the PCB, flex cable or lens.
5. Park the antenna in the bay at the opposite end from USB. Keep the coax relaxed;
   do not pull on the tiny antenna connector. Check actual antenna dimensions.
6. Plug in USB-C with the cover off. Route the cable over the saddle and through
   the side notch. A small pad on the saddle can match the actual cable height.
   Feed the tie through the tunnel and around the cable without crushing it.
7. Check the camera alignment, then fit the cover using four screws. The cover's
   locating ribs go inside the shell. Screws should seat without forcing the cover.
8. For overhead use, secure the mounting ears with screws or use a retaining strap.
   Tape can position the flat back, but verify retention before leaving it overhead.
   Leave the side vents clear; thin spacers at the mounting ears can preserve rear
   airflow when the roof otherwise blocks the back vents.

The enclosure is ventilated and has an open optical aperture. It is not sealed
against water, dust or greenhouse spray.

## Required physical checks

- Measure the total fin-tip-to-lens-tip distance, lens centre relative to the PCB,
  plug body dimensions, cable diameter, and antenna patch dimensions.
- Verify that clamping holds both heatsinks and that neither can move relative
  to the board. Confirm there is no pressure on solder joints or the ribbon.
- Confirm full USB insertion and a relaxed cable route with the cover closed.
- Take the same image with and without the cover. Check all image corners for
  shading, reflections or changes in the field of view; adjust the opening if needed.
- Run a normal picture-testing session and check temperature and image stability.
  Ventilation performance, RF performance, grip strength, and mounting strength
  have not been measured. Maintain a separate mount check before overhead use.

## Editing and rebuilding

Open the F3D and use **Modify → Change Parameters**. Fit-related parameters include
`sink_l`, `sink_w`, `sink_h`, `sink_bottom`, `jaw_gap`, `pad`, `lens_dx`,
`lens_opening`, `case_depth`, `fit`, `pilot`, and `clearance`. `lens_tip` and the USB
plug dimensions describe reference geometry; changing those alone does not move
the physical camera or automatically resize every surrounding feature. Review the
assembly and interference after changes. The holder is intended for the confirmed
twin 10 mm heatsinks; it is not a general-purpose clamp over arbitrary ranges.

To regenerate: in Fusion choose **Utilities → Add-Ins → Scripts and Add-Ins**,
add this `camera_enclosure` folder “from device,” and run **CameraEnclosure**.
No third-party Python packages are needed inside Fusion. Parameters are near the
top of `CameraEnclosure.py`. The script creates a new document and overwrites its
own named outputs in `results/camera_enclosure/`; preserve a copy before revising.
It does not export changes made manually to an already-open model. For those,
export a new F3D and new meshes from Fusion after your edits.

## Verification performed

- Native Fusion build: five printable components, each exactly one solid body.
- Feature history: no reported warnings or errors.
- Native interference analysis: no intersecting volumes among printed parts and
  the simplified electronics envelopes. Fasteners and pads are not modelled.
- Recompute trials: case width 102 mm, module X at `ear + 40 mm`, camera opening
  30 mm, and locating clearance 0.4 mm; all passed and were restored before export.
- Five binary STL meshes: closed manifold edges, consistent winding, positive
  volume, no degenerate triangles, millimetre dimensions, placed on Z=0.
- Native archive integrity checked and reopened in installed Fusion.
- No physical print, Bambu Studio slicing, hardware fit test, or thermal test.

## Sources

- [User's Amazon product](https://www.amazon.com/dp/B0C69FFVHH).
- [Seeed specifications and mechanical-resource links](https://wiki.seeedstudio.com/xiao_esp32s3_getting_started/).
  Board footprint is 21 × 17.8 mm; shipped camera revisions vary. The user's photo
  specifically identifies OV3660. The stock 15 mm height is not a measurement of
  this modified assembly.
- [Bambu P1S official quick-start guide and specifications](https://cdn1.bambulab.com/documentation/quick-start-2024-01-17/Quick-Start-P1S_en.pdf).
- Four supplied photos, IMG_7576–IMG_7579; dimensional confirmation in this chat.

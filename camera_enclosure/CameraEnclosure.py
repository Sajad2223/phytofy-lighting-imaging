"""Build the XIAO camera test enclosure in Autodesk Fusion (millimetres).

Run this folder from Fusion's Scripts and Add-Ins dialog. The script creates a
new document, leaving existing designs untouched. See README.md for fit limits.
"""
from pathlib import Path
import json
import math
import struct
import traceback

import adsk.core as core
import adsk.fusion as fusion


PROJECT = Path(__file__).resolve().parents[1]
OUTPUT = PROJECT / "results" / "camera_enclosure"
TEMP = PROJECT / "tmp" / "camera_enclosure"

# Dimensions tagged ESTIMATE need physical measurement before the final print.
PARAMETERS = [
    ("case_w", "100 mm", "Main enclosure width; excludes mounting ears"),
    ("case_h", "70 mm", "Main enclosure height"),
    ("case_depth", "40 mm", "Back outside face to cover mating plane"),
    ("wall", "2.4 mm", "Shell wall, back and front cover thickness"),
    ("ear", "8 mm", "Mounting ear extension on each side"),
    ("fit", "0.3 mm", "Cover locating rib clearance per side"),
    ("module_x", "ear + 39 mm", "Module centre along antenna-to-USB direction"),
    ("module_y", "case_h / 2", "Module centre across board"),
    ("pcb_l", "21 mm", "Seeed nominal PCB length; verify actual board"),
    ("pcb_w", "17.8 mm", "Seeed nominal PCB width"),
    ("sink_l", "20 mm", "USER CONFIRMED: two 10 mm cubes side by side along USB axis"),
    ("sink_w", "10 mm", "USER CONFIRMED: combined heatsink width"),
    ("sink_h", "10 mm", "USER CONFIRMED: heatsink height"),
    ("sink_bottom", "16 mm", "Heatsink fin tips above enclosure back face"),
    ("pad", "1 mm", "Proposed nonconductive silicone pad thickness per jaw"),
    ("jaw_gap", "sink_w + 2 * pad", "Adjust in CAD; physical slots allow about +/- 1.5 mm per jaw"),
    ("lens_dx", "8 mm", "ESTIMATE: lens centre offset toward USB from PCB centre"),
    ("lens_tip", "sink_bottom + sink_h + 15 mm", "ESTIMATE: actual lens tip; 15 mm stack above heatsink"),
    ("lens_opening", "28 mm", "Generous optical opening; verify no image corner shading"),
    ("usb_plug_l", "24 mm", "ESTIMATE: plug body length after the socket"),
    ("usb_plug_w", "12 mm", "ESTIMATE: USB plug body width"),
    ("usb_plug_t", "7 mm", "ESTIMATE: USB plug body thickness"),
    ("pilot", "2.6 mm", "M3 plastic pilot, tune using actual printer and screws"),
    ("clearance", "3.4 mm", "M3 clearance hole"),
]


def point(x, y, z=0):
    return core.Point3D.create(x, y, z)


class Builder:
    """Small collection of native sketch/extrude operations with expressions."""

    def __init__(self, design):
        self.design = design
        self.root = design.rootComponent

    def value(self, expression):
        return self.design.unitsManager.evaluateExpression(str(expression), "mm")

    def component(self, name):
        occurrence = self.root.occurrences.addNewComponent(core.Matrix3D.create())
        occurrence.component.name = name
        return occurrence

    def sketch(self, component, z, name):
        if abs(self.value(z)) < 1e-8:
            plane = component.xYConstructionPlane
        else:
            planes = component.constructionPlanes
            inp = planes.createInput()
            inp.setByOffset(component.xYConstructionPlane, core.ValueInput.createByString(z))
            plane = planes.add(inp)
            plane.name = name + " level"
            plane.isLightBulbOn = False
        sketch = component.sketches.add(plane)
        sketch.name = name
        sketch.isComputeDeferred = True
        return sketch

    def locate(self, sketch, vertex, x, y):
        """Constrain an anchor in both axes, including anchors on an origin axis."""
        for expr, orientation, axis in [
            (x, fusion.DimensionOrientations.HorizontalDimensionOrientation, "x"),
            (y, fusion.DimensionOrientations.VerticalDimensionOrientation, "y"),
        ]:
            if abs(self.value(expr)) < 1e-8:
                constraints = sketch.geometricConstraints
                if axis == "x":
                    constraints.addVerticalPoints(sketch.originPoint, vertex)
                else:
                    constraints.addHorizontalPoints(sketch.originPoint, vertex)
            else:
                dim = sketch.sketchDimensions.addDistanceDimension(
                    sketch.originPoint, vertex, orientation, point(1, 1))
                dim.parameter.expression = expr

    def rectangle(self, sketch, x, y, width, height):
        xv, yv, wv, hv = map(self.value, (x, y, width, height))
        lines = sketch.sketchCurves.sketchLines.addTwoPointRectangle(
            point(xv, yv), point(xv + wv, yv + hv))
        dims = sketch.sketchDimensions
        for line, expr, orient in [
            (lines[0], width, fusion.DimensionOrientations.HorizontalDimensionOrientation),
            (lines[1], height, fusion.DimensionOrientations.VerticalDimensionOrientation),
        ]:
            dim = dims.addDistanceDimension(line.startSketchPoint, line.endSketchPoint,
                                           orient, point(xv + wv + .3, yv + hv + .3))
            dim.parameter.expression = expr
        self.locate(sketch, lines[0].startSketchPoint, x, y)

    def circle(self, sketch, x, y, diameter):
        circle = sketch.sketchCurves.sketchCircles.addByCenterRadius(
            point(self.value(x), self.value(y)), self.value(diameter) / 2)
        sketch.sketchDimensions.addDiameterDimension(circle, point(1, 1)).parameter.expression = diameter
        self.locate(sketch, circle.centerSketchPoint, x, y)

    def extrude(self, component, sketch, height, operation, name):
        sketch.isComputeDeferred = False
        profiles = core.ObjectCollection.create()
        for profile in sketch.profiles:
            profiles.add(profile)
        if not profiles.count:
            raise RuntimeError("No closed profile: " + name)
        inp = component.features.extrudeFeatures.createInput(profiles, operation)
        inp.setDistanceExtent(False, core.ValueInput.createByString(height))
        feature = component.features.extrudeFeatures.add(inp)
        feature.name = name
        if operation == fusion.FeatureOperations.NewBodyFeatureOperation:
            feature.bodies[0].name = name
        sketch.isVisible = False
        return feature

    def box(self, component, name, x, y, z, width, height, depth, operation):
        sketch = self.sketch(component, z, name + " sketch")
        self.rectangle(sketch, x, y, width, height)
        return self.extrude(component, sketch, depth, operation, name)

    def holes(self, component, name, centres, z, diameter, depth):
        for index, (x, y) in enumerate(centres, 1):
            sketch = self.sketch(component, z, f"{name} {index} sketch")
            self.circle(sketch, x, y, diameter)
            feature = self.extrude(component, sketch, depth, fusion.FeatureOperations.CutFeatureOperation, f"{name} {index}")
        return feature

    def round_vertical_corners(self, component):
        edges=core.ObjectCollection.create()
        for edge in component.bRepBodies[0].edges:
            box=edge.boundingBox
            if abs(box.maxPoint.x-box.minPoint.x)<1e-7 and abs(box.maxPoint.y-box.minPoint.y)<1e-7:
                edges.add(edge)
        inp=component.features.filletFeatures.createInput()
        inp.edgeSetInputs.addConstantRadiusEdgeSet(edges,core.ValueInput.createByString("3 mm"),True)
        component.features.filletFeatures.add(inp).name="Rounded outside corners"

    def color(self, component, name, rgb):
        appearance = self.design.appearances.add(name)
        appearance.color = core.Color.create(*rgb, 255)
        appearance.roughness = .65
        for body in component.bRepBodies:
            body.appearance = appearance


def orient_stl(path, flip=False):
    """Put binary millimetre STL on the bed; cover outer face goes down."""
    data = bytearray(path.read_bytes())
    count = struct.unpack_from("<I", data, 80)[0]
    if len(data) != 84 + count * 50:
        raise ValueError("Unexpected STL format: " + str(path))
    vertices = []
    for i in range(count):
        offset = 84 + i * 50
        if flip:
            n = struct.unpack_from("<3f", data, offset)
            struct.pack_into("<3f", data, offset, n[0], -n[1], -n[2])
        for j in range(3):
            pos = offset + 12 + 12 * j
            x, y, z = struct.unpack_from("<3f", data, pos)
            vertices.append((pos, x, -y if flip else y, -z if flip else z))
    minima = [min(v[k] for v in vertices) for k in (1, 2, 3)]
    for pos, x, y, z in vertices:
        struct.pack_into("<3f", data, pos, x-minima[0], y-minima[1], z-minima[2])
    path.write_bytes(data)


def run(context):
    app = core.Application.get()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    TEMP.mkdir(parents=True, exist_ok=True)
    try:
        doc = app.documents.add(core.DocumentTypes.FusionDesignDocumentType)
        doc.name = "XIAO Camera Test Box - measured heatsinks - prototype v1"
        design = fusion.Design.cast(app.activeProduct)
        design.designType = fusion.DesignTypes.ParametricDesignType
        if hasattr(design, "designIntent"):
            design.designIntent = fusion.DesignIntentTypes.HybridDesignIntentType
        design.unitsManager.distanceDisplayUnits = fusion.DistanceUnits.MillimeterDistanceUnits
        for name, expression, comment in PARAMETERS:
            design.userParameters.add(name, core.ValueInput.createByString(expression), "mm", comment)
        b = Builder(design)
        new = fusion.FeatureOperations.NewBodyFeatureOperation
        join = fusion.FeatureOperations.JoinFeatureOperation
        cut = fusion.FeatureOperations.CutFeatureOperation
        shell_occ = b.component("01 Shell - print back face down")
        shell = shell_occ.component
        b.box(shell, "Outer shell", "ear", "0 mm", "0 mm", "case_w", "case_h", "case_depth", new)
        b.round_vertical_corners(shell)
        b.box(shell, "Open cavity", "ear+wall", "wall", "wall", "case_w-2*wall", "case_h-2*wall", "case_depth", cut)

        # Four integrated corner posts, with pilot holes open toward the cover.
        for x in ("ear", "ear+case_w-9 mm"):
            for y in ("0 mm", "case_h-9 mm"):
                b.box(shell, "Cover screw post", x, y, "wall", "9 mm", "9 mm", "case_depth-wall", join)
        corners = [(x,y) for x in ("ear+5.5 mm", "ear+case_w-5.5 mm")
                   for y in ("5.5 mm", "case_h-5.5 mm")]
        b.holes(shell, "Cover M3 pilot holes", corners, "case_depth-12 mm", "pilot", "13 mm")

        # Ears are flush with the rear face for tape or screws to the box roof.
        for x in ("0 mm", "ear+case_w-2 mm"):
            b.box(shell, "Roof mounting ear", x, "17 mm", "0 mm", "ear+2 mm", "case_h-34 mm", "3.2 mm", join)
        b.holes(shell, "Roof mounting holes", [(x,y) for x in ("4 mm", "case_w+2*ear-4 mm")
                                               for y in ("24 mm", "case_h-24 mm")], "0 mm", "4.3 mm", "4 mm")
        for x in ("ear+10 mm", "ear+case_w-13 mm"):
            b.box(shell, "Mounting strap slot", x, "20 mm", "0 mm", "3 mm", "case_h-40 mm", "wall", cut)

        # Side slots bridge only 3 mm when the shell is printed back-down.
        vent_sk = b.sketch(shell, "10 mm", "Side ventilation slots")
        for n in range(9):
            for y in ("0 mm", "case_h-wall"):
                b.rectangle(vent_sk, f"ear+15 mm+{n}*6 mm", y, "3 mm", "wall")
        b.extrude(shell, vent_sk, "case_depth-17 mm", cut, "Side ventilation")
        back_sk = b.sketch(shell, "0 mm", "Rear heatsink ventilation")
        for n in range(5):
            b.rectangle(back_sk, f"module_x-12 mm+{n}*5 mm", "module_y-8 mm", "3 mm", "16 mm")
        b.extrude(shell, back_sk, "wall", cut, "Rear ventilation")
        b.box(shell, "USB cable service notch", "ear+case_w-wall", "module_y-7 mm", "23 mm", "wall+1 mm", "14 mm", "case_depth", cut)

        mounts = [(f"module_x+{dx} mm", f"module_y+{dy} mm") for dx in (-16,16) for dy in (-15,15)]
        for x,y in mounts:
            b.box(shell, "Carrier support", f"({x})-3.5 mm", f"({y})-3.5 mm", "wall", "7 mm", "7 mm", "6 mm-wall", join)
        b.holes(shell, "Carrier M3 pilots", mounts, "1.2 mm", "pilot", "5 mm")
        b.box(shell, "Cable strain relief saddle", "ear+80 mm", "module_y-5 mm", "wall", "8 mm", "10 mm", "25.5 mm-wall", join)
        b.box(shell, "Zip tie tunnel below cable", "ear+81.5 mm", "module_y-6 mm", "18 mm", "5 mm", "12 mm", "3 mm", cut)
        b.color(shell, "Shell slate blue", (55,80,101))

        lid_occ = b.component("02 Front cover - print outside face down")
        lid = lid_occ.component
        b.box(lid, "Front cover", "ear", "0 mm", "case_depth", "case_w", "case_h", "wall", new)
        b.round_vertical_corners(lid)
        b.holes(lid, "Unobstructed camera aperture", [("module_x+lens_dx","module_y")], "case_depth", "lens_opening", "wall")
        b.holes(lid, "Cover M3 clearance holes", corners, "case_depth", "clearance", "wall")
        # Segmented locating ribs clear corner posts and the USB cable opening.
        for y in ("wall+fit", "case_h-wall-fit-1.6 mm"):
            b.box(lid, "Cover long locating rib", "ear+12 mm", y, "case_depth-2.6 mm", "case_w-24 mm", "1.6 mm", "2.6 mm", join)
        b.box(lid, "Cover left locating rib", "ear+wall+fit", "12 mm", "case_depth-2.6 mm", "1.6 mm", "case_h-24 mm", "2.6 mm", join)
        for y in ("12 mm", "module_y+8 mm"):
            b.box(lid, "Cover USB side locating rib", "ear+case_w-wall-fit-1.6 mm", y, "case_depth-2.6 mm", "1.6 mm", "15 mm", "2.6 mm", join)
        front_sk = b.sketch(lid, "case_depth", "Front ventilation slots")
        for n in range(5):
            b.rectangle(front_sk, f"ear+62 mm+{n}*5 mm", "12 mm", "2.5 mm", "12 mm")
        b.extrude(lid, front_sk, "wall", cut, "Front ventilation")
        b.color(lid, "Cover light grey", (205,214,220))

        carrier_occ = b.component("03 Removable heatsink carrier - print flat")
        carrier = carrier_occ.component
        b.box(carrier, "Carrier base", "module_x-20 mm", "module_y-19 mm", "6 mm", "40 mm", "38 mm", "4 mm", new)
        b.box(carrier, "Heatsink airflow window", "module_x-sink_l/2-2 mm", "module_y-sink_w/2-2 mm", "6 mm", "sink_l+4 mm", "sink_w+4 mm", "4 mm", cut)
        for x in ("module_x-sink_l/2", "module_x+sink_l/2-2 mm"):
            b.box(carrier, "Fin end support rib", x, "module_y-sink_w/2-4 mm", "6 mm", "2 mm", "sink_w+8 mm", "4 mm", join)
            b.box(carrier, "Raised fin tip support", x, "module_y-sink_w/2", "10 mm", "2 mm", "sink_w", "sink_bottom-10 mm", join)
        b.holes(carrier, "Carrier fixing clearance", mounts, "6 mm", "clearance", "4 mm")
        jaw_screws = [(f"module_x+{dx} mm", f"module_y+{dy} mm") for dx in (-9,9) for dy in (-13,13)]
        b.holes(carrier, "Jaw bolt clearance", jaw_screws, "6 mm", "clearance", "4 mm")
        # Hex nut recesses are open underneath; install nuts before the carrier.
        radius = .58 / math.sqrt(3)
        for index, (x,y) in enumerate(jaw_screws,1):
            nuts = b.sketch(carrier, "6 mm", f"M3 nut recess {index}")
            cx,cy=b.value(x),b.value(y)
            circle=nuts.sketchCurves.sketchCircles.addByCenterRadius(point(cx,cy),radius)
            circle.isConstruction=True
            nuts.sketchDimensions.addDiameterDimension(circle,point(cx+.4,cy+.4)).parameter.expression="5.8 mm / cos(30 deg)"
            b.locate(nuts,circle.centerSketchPoint,x,y)
            verts=[point(cx+radius*math.cos(i*math.pi/3),cy+radius*math.sin(i*math.pi/3)) for i in range(6)]
            edges=[nuts.sketchCurves.sketchLines.addByTwoPoints(verts[i],verts[(i+1)%6]) for i in range(6)]
            constraints=nuts.geometricConstraints
            for edge in edges:
                constraints.addCoincident(edge.startSketchPoint,circle)
            for edge in edges[1:]:
                constraints.addEqual(edges[0],edge)
            constraints.addHorizontal(edges[1])
            b.extrude(carrier,nuts,"2.5 mm",cut,f"M3 captive nut pocket {index}")
        b.color(carrier, "Carrier orange", (230,139,57))

        jaws=[]
        for side in (-1,1):
            occ=b.component("04 Lower adjustable jaw" if side < 0 else "05 Upper adjustable jaw")
            jaw=occ.component
            if side<0:
                foot_y="module_y-jaw_gap/2-11 mm"
                wall_y="module_y-jaw_gap/2-2 mm"
                slot_y="module_y-16.2 mm"
            else:
                foot_y="module_y+jaw_gap/2"
                wall_y=foot_y
                slot_y="module_y+9.8 mm"
            b.box(jaw,"Jaw foot", "module_x-12 mm",foot_y,"10 mm","24 mm","11 mm","3 mm",new)
            b.box(jaw,"Padded clamp wall","module_x-12 mm",wall_y,"13 mm","24 mm","2 mm","sink_bottom+sink_h-0.5 mm-13 mm",join)
            for dx in (-9,9):
                b.box(jaw,"Jaw adjustment slot",f"module_x+{dx} mm-1.7 mm",slot_y,"10 mm","3.4 mm","6.4 mm","3 mm",cut)
            b.color(jaw,"Jaw dark orange " + str(side),(191,101,38))
            jaws.append(occ)

        # Simplified reference solids are labelled, hidden in the saved model,
        # and never exported as printable parts. They are not manufacturer CAD.
        reference=b.component("REFERENCE ONLY - approximate electronics - DO NOT PRINT")
        ref=reference.component
        for dx in (-10,0):
            b.box(ref,"Confirmed 10 mm heatsink envelope",f"module_x+{dx} mm","module_y-sink_w/2","sink_bottom","10 mm","sink_w","sink_h",new)
        b.box(ref,"Nominal PCB envelope","module_x-pcb_l/2","module_y-pcb_w/2","sink_bottom+sink_h","pcb_l","pcb_w","1.2 mm",new)
        b.box(ref,"Estimated expansion board","module_x-pcb_l/2","module_y-pcb_w/2","sink_bottom+sink_h+4 mm","pcb_l","pcb_w","1.2 mm",new)
        b.box(ref,"Estimated lens housing","module_x+lens_dx-5 mm","module_y-5 mm","lens_tip-9 mm","10 mm","10 mm","5 mm",new)
        lens=b.sketch(ref,"lens_tip-4 mm","Estimated lens barrel")
        b.circle(lens,"module_x+lens_dx","module_y","8 mm")
        b.extrude(ref,lens,"4 mm",new,"Estimated lens barrel")
        b.box(ref,"Estimated USB plug body","module_x+pcb_l/2+1.5 mm","module_y-usb_plug_w/2","23.5 mm","usb_plug_l","usb_plug_w","usb_plug_t",new)
        b.box(ref,"Antenna parking envelope - estimate","ear+4 mm","module_y-17 mm","3 mm","15 mm","34 mm","0.5 mm",new)
        b.color(ref,"Reference electronics charcoal",(54,57,60))

        parts=[shell_occ,lid_occ,carrier_occ]+jaws
        design.computeAll()
        report={"prototype":True,"confirmed_heatsinks_mm":[20,10,10],"parts":[],"timeline_issues":[]}
        for item in design.timeline:
            entity=item.entity
            if hasattr(entity,"healthState") and entity.healthState != fusion.FeatureHealthStates.HealthyFeatureHealthState:
                report["timeline_issues"].append({"name":getattr(entity,"name",""),"message":entity.errorOrWarningMessage})
        report["parameter_checks"]=[]
        for name, trial in [("case_w","102 mm"),("module_x","ear+40 mm"),("lens_opening","30 mm"),("fit","0.4 mm")]:
            parameter=design.userParameters.itemByName(name)
            original=parameter.expression
            try:
                parameter.expression=trial
                design.computeAll()
                problems=[getattr(t.entity,"name","") for t in design.timeline
                          if hasattr(t.entity,"healthState") and t.entity.healthState != fusion.FeatureHealthStates.HealthyFeatureHealthState]
                report["parameter_checks"].append({"name":name,"trial":trial,"issues":problems})
            finally:
                parameter.expression=original
                design.computeAll()
        objects=core.ObjectCollection.create()
        for occ in parts+[reference]: objects.add(occ)
        interference_input=design.createInterferenceInput(objects)
        interference_input.areCoincidentFacesIncluded=False
        interferences=design.analyzeInterference(interference_input)
        report["interferences"]=[{"one":r.entityOne.name,"two":r.entityTwo.name,"volume_mm3":r.interferenceBody.volume*1000} for r in interferences]
        if report["timeline_issues"] or report["interferences"] or any(p["issues"] for p in report["parameter_checks"]):
            (TEMP/"failed_checks.json").write_text(json.dumps(report,indent=2))
            raise RuntimeError("Model checks require review; see tmp/camera_enclosure/failed_checks.json")
        manager=design.exportManager
        for occ, stem in zip(parts, ["shell", "front_cover", "carrier", "jaw_lower", "jaw_upper"]):
            comp=occ.component
            if comp.bRepBodies.count!=1 or not comp.bRepBodies[0].isSolid:
                raise RuntimeError("Part must be one solid: " + comp.name)
            body=comp.bRepBodies[0]
            body.name=comp.name
            stl_path=OUTPUT/(stem+".stl")
            opts=manager.createSTLExportOptions(body,str(stl_path))
            opts.unitType=fusion.DistanceUnits.MillimeterDistanceUnits
            opts.meshRefinement=fusion.MeshRefinementSettings.MeshRefinementHigh
            opts.isBinaryFormat=True
            if not manager.execute(opts): raise RuntimeError("STL export failed: "+stem)
            orient_stl(stl_path,flip=(occ==lid_occ))
            if not manager.execute(manager.createSTEPExportOptions(str(OUTPUT/(stem+".step")),comp)):
                raise RuntimeError("STEP export failed: "+stem)
            box=body.boundingBox
            report["parts"].append({"name":stem,"volume_mm3":body.volume*1000,
                "bounds_mm":[(box.maxPoint.x-box.minPoint.x)*10,(box.maxPoint.y-box.minPoint.y)*10,(box.maxPoint.z-box.minPoint.z)*10]})
        report["parameters"]=[{"name":p.name,"expression":p.expression,"mm":p.value*10,"comment":p.comment} for p in design.userParameters]
        reference.isLightBulbOn=False
        viewport=app.activeViewport
        camera=viewport.camera
        camera.viewOrientation=core.ViewOrientations.IsoTopRightViewOrientation
        camera.isFitView=True
        camera.isPerspective=False
        viewport.camera=camera
        viewport.fit()
        viewport.refresh()
        viewport.saveAsImageFile(str(OUTPUT/"assembled.png"),1600,1100)
        reference.isLightBulbOn=True
        viewport.refresh()
        viewport.saveAsImageFile(str(OUTPUT/"assembled_with_reference.png"),1600,1100)
        lid_occ.isLightBulbOn=False
        reference.isLightBulbOn=True
        viewport.refresh()
        viewport.saveAsImageFile(str(OUTPUT/"inside_with_reference.png"),1600,1100)
        reference.isLightBulbOn=False
        viewport.refresh()
        viewport.saveAsImageFile(str(OUTPUT/"inside.png"),1600,1100)
        lid_occ.isLightBulbOn=True
        if not manager.execute(manager.createFusionArchiveExportOptions(str(OUTPUT/"XIAO_camera_test_box_v1.f3d"))):
            raise RuntimeError("Fusion archive export failed")
        (OUTPUT/"design_checks.json").write_text(json.dumps(report,indent=2)+"\n")
        (TEMP/"status.txt").write_text("SUCCESS\n")
        app.userInterface.messageBox("Camera enclosure created. Five printable parts and editable Fusion archive saved in results/camera_enclosure.\n\nHeatsinks: confirmed 20 x 10 x 10 mm. Remaining camera/USB fit is provisional; see the guide before printing.")
    except Exception:
        message=traceback.format_exc()
        (TEMP/"status.txt").write_text(message)
        app.userInterface.messageBox(message)

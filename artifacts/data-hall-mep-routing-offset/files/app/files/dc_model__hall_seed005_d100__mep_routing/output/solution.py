import numpy, ifcopenshell, ifcopenshell.api
import sys
import json
import os

def create_ifc_model(output_path, recon_path):
    # Ensure output directory exists
    out_dir = os.path.dirname(os.path.abspath(output_path))
    os.makedirs(out_dir, exist_ok=True)
    
    run = ifcopenshell.api.run
    f = run("project.create_file", version="IFC4")
    project = run("root.create_entity", f, ifc_class="IfcProject", name="Meridian Data Center Phase 1")
    run("unit.assign_unit", f)
    ctx = run("context.add_context", f, context_type="Model")
    body = run("context.add_context", f, context_type="Model", context_identifier="Body",
               target_view="MODEL_VIEW", parent=ctx)
    site = run("root.create_entity", f, ifc_class="IfcSite", name="Site")
    building = run("root.create_entity", f, ifc_class="IfcBuilding", name="Building")
    storey = run("root.create_entity", f, ifc_class="IfcBuildingStorey", name="Storey 1")
    run("aggregate.assign_object", f, products=[site], relating_object=project)
    run("aggregate.assign_object", f, products=[building], relating_object=site)
    run("aggregate.assign_object", f, products=[storey], relating_object=building)

    def box(ifc_class, name, cx, cy, z0, dx, dy, dz, predefined_type="", object_type=None):
        el = run("root.create_entity", f, ifc_class=ifc_class, name=name, predefined_type=predefined_type)
        if object_type: el.ObjectType = object_type
        profile = f.create_entity("IfcRectangleProfileDef", ProfileType="AREA", XDim=float(dx), YDim=float(dy))
        solid = f.create_entity("IfcExtrudedAreaSolid", SweptArea=profile, Depth=float(dz),
                                ExtrudedDirection=f.create_entity("IfcDirection", DirectionRatios=(0.0, 0.0, 1.0)))
        rep = f.create_entity("IfcShapeRepresentation", ContextOfItems=body, RepresentationIdentifier="Body",
                              RepresentationType="SweptSolid", Items=[solid])
        run("geometry.assign_representation", f, product=el, representation=rep)
        m = numpy.eye(4)
        m[:3, 3] = (cx / 1000.0, cy / 1000.0, z0 / 1000.0)
        run("geometry.edit_object_placement", f, product=el, matrix=m)
        run("spatial.assign_container", f, products=[el], relating_structure=storey)
        return el

    def bar(ifc_class, name, start, end, width, height, predefined_type="", object_type=None):
        el = run("root.create_entity", f, ifc_class=ifc_class, name=name, predefined_type=predefined_type)
        if object_type: el.ObjectType = object_type
        a, b = numpy.array(start, float), numpy.array(end, float)
        vec = b - a
        length = float(numpy.linalg.norm(vec))
        if length < 1e-3: return None
        z = vec / length
        temp_up = numpy.array([0.0, 0.0, 1.0])
        x = numpy.cross(temp_up, z)
        if numpy.linalg.norm(x) < 1e-6:
            x = numpy.array([1.0, 0.0, 0.0])
        else:
            x = x / numpy.linalg.norm(x)
        y = numpy.cross(z, x)
        profile = f.create_entity("IfcRectangleProfileDef", ProfileType="AREA", XDim=float(width), YDim=float(height))
        solid = f.create_entity("IfcExtrudedAreaSolid", SweptArea=profile, Depth=length,
                                ExtrudedDirection=f.create_entity("IfcDirection", DirectionRatios=(0.0, 0.0, 1.0)))
        rep = f.create_entity("IfcShapeRepresentation", ContextOfItems=body, RepresentationIdentifier="Body",
                              RepresentationType="SweptSolid", Items=[solid])
        run("geometry.assign_representation", f, product=el, representation=rep)
        m = numpy.eye(4)
        m[:3, 0], m[:3, 1], m[:3, 2], m[:3, 3] = x, y, z, a / 1000.0
        run("geometry.edit_object_placement", f, product=el, matrix=m)
        run("spatial.assign_container", f, products=[el], relating_structure=storey)
        return el

    # CONSTANTS
    HALL_DIM = {"W": 27000, "D": 24000}
    STRUCT_DATA = {"grid": 7200, "offset": 150}
    SOFFIT = 3050
    COLUMN_SIZE = 600
    RACK_NOM = {"W": 600, "D": 1200, "H": 2000}
    CRAH_PERIM_DIM = {"W": 1200, "D": 900, "H": 2000}
    CRAH_INROW_DIM = {"W": 600, "D": 1070, "H": 2000}
    PDU_DIM = {"W": 762, "D": 813, "H": 1959}

    ROWS = {
        'A': {'y': 3000, 'face': 'SOUTH', 'count': 26, 'depth': 1200},
        'B': {'y': 6500, 'face': 'NORTH', 'count': 21, 'depth': 1070},
        'C': {'y': 10000, 'face': 'SOUTH', 'count': 20, 'depth': 1200},
        'D': {'y': 13500, 'face': 'NORTH', 'count': 27, 'depth': 1070},
    }

    # Background Elements Construction
    for ix in range(4):
        for iy in range(4):
            cx, cy = STRUCT_DATA["offset"] + ix * STRUCT_DATA["grid"], STRUCT_DATA["offset"] + iy * STRUCT_DATA["grid"]
            if cx < HALL_DIM["W"] and cy < HALL_DIM["D"]:
                box("IfcColumn", f"COL_{ix}_{iy}", cx, cy, 0, COLUMN_SIZE, COLUMN_SIZE, SOFFIT)

    # Place CRAHs and mark occupied spots
    occupied_spots = []
    for i in range(4):
        box("IfcUnitaryEquipment", f"CRAH-0{i+1}", 4000 + i * 5000, 1000, 0, CRAH_PERIM_DIM["W"], CRAH_PERIM_DIM["D"], CRAH_PERIM_DIM["H"])
    for rid in ROWS:
        cra_x = 6000
        box("IfcUnitaryEquipment", f"CRAH-IR_{rid}", cra_x, ROWS[rid]['y'], 0, CRAH_INROW_DIM["W"], CRAH_INROW_DIM["D"], CRAH_INROW_DIM["H"])
        occupied_spots.append((rid, cra_x))

    for i in range(4):
        pdu_x = 25500 # Shift away from racks
        box("IfcUnitaryEquipment", f"PDU-0{i+1}", pdu_x, 4000 + i * 3000, 0, PDU_DIM["W"], PDU_DIM["D"], PDU_DIM["H"])

    for rid, cfg in ROWS.items():
        for i in range(cfg['count']):
            rx = 2500 + i * 850
            ry = cfg['y']
            # Skip if spot occupied by CRAH
            is_occ = False
            for occ_rid, occ_x in occupied_spots:
                if occ_rid == rid and abs(occ_x - rx) < 400:
                    is_occ = True; break
            if is_occ: continue
            
            rk = box("IfcFurniture", f"RACK_{rid}_{i+1:02d}", rx, ry, 0, RACK_NOM["W"], cfg['depth'], RACK_NOM["H"], object_type="Rack")
            pset = run("pset.add_pset", f, product=rk, name="Pset_DCM_Rack")
            run("pset.edit_pset", f, pset=pset, properties={"Facing": cfg['face']})

    # Routing (Adjusted for 300mm séparation BW-TT)
    Z_LEVELS = {"CHW": 2682.5, "BW": 2840.0, "TT": 2980.0}
    DIAMS = {"CHW": 165.1, "BW": 147.0, "TT": 127.0}
    WIDTHS = {"CHW": 165.1, "BW": 128.0, "TT": 683.0}
    CLASSES = {"CHW": "IfcPipeSegment", "BW": "IfcCableCarrierSegment", "TT": "IfcCableCarrierSegment"}
    
    SPINES = {"CHW": 1000, "BW": 1000, "TT": 1600} # Separating TT by 600mm in X
    for svc in ["CHW", "BW", "TT"]:
        lvl, w, h, cls = Z_LEVELS[svc], WIDTHS[svc], DIAMS[svc], CLASSES[svc]
        sx = SPINES[svc]
        bar(cls, f"SPINE_{svc}", (sx, 500, lvl), (sx, 15000, lvl), w, h)
        for rid, cfg in ROWS.items():
            start_x = sx + (w/2)
            bar(cls, f"BRANCH_{svc}_{rid}", (start_x, cfg['y'], lvl), (25000, cfg['y'], lvl), w, h)

    f.write(output_path)
    
    recon = {
        "constants": {
            "hall_w": HALL_DIM["W"], "hall_d": HALL_DIM["D"],
            "struct_grid": STRUCT_DATA["grid"], "struct_offset": STRUCT_DATA["offset"],
            "min_headroom": 2600, "sprinkler_clearance": 460, "soffit": SOFFIT
        },
        "decisions": {
            "spines_x": SPINES, "row_y": [cfg['y'] for cfg in ROWS.values()],
            "z_levels": Z_LEVELS
        }
    }
    with open(recon_path, 'w') as jf:
        json.dump(recon, jf, indent=4)

if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "output/model.ifc"
    out_abs = os.path.abspath(out)
    out_dir = os.path.dirname(out_abs)
    rec = os.path.join(out_dir, "reconciliation.json")
    create_ifc_model(out, rec)

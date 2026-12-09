import ifcopenshell
import ifcopenshell.api
import sys

def create_box(shell, name, pos, size, cls="IfcBuildingElementProxy", obj_type=""):
    elem = shell.create_entity(cls)
    elem.Name = name
    elem.ObjectType = obj_type
    loc_pt = shell.create_entity("IfcCartesianPoint")
    loc_pt.Coordinates = tuple(float(x) for x in pos)
    ax2 = shell.create_entity("IfcAxis2Placement3D", Location=loc_pt)
    place = shell.create_entity("IfcLocalPlacement", RelativePlacement=ax2)
    elem.ObjectPlacement = place
    # Simple box approximation via a proxy rep
    try:
        w, d, h = size
        prof = shell.create_entity("IfcRectangleProfileDef", XDim=float(w), YDim=float(d))
        dir_v = shell.create_entity("IfcDirection", DirectionRatios=(0.0, 0.0, 1.0))
        axis = shell.create_entity("IfcAxis", Direction=dir_v)
        solid = shell.create_entity("IfcExtrudedAreaSolid", Profile=prof, ExtrudedAmount=float(h), Axis=axis)
        repr = shell.create_entity("IfcShapeRepresentation", RepresentationIdentifier="Body", RepresentationType="Brep")
        repr.Items = [solid]
        shape = shell.create_entity("IfcProductDefinitionShape", Representations=[repr])
        elem.Representation = shape
    except:
        pass
    return elem

def build_model(out_path):
    shell = ifcopenshell.file(schema="IFC4")
    proj = shell.create_entity("IfcProject", Name="DC Project")
    site = shell.create_entity("IfcSite", Name="DC Site")
    bldg = shell.create_entity("IfcBuilding", Name="DC Bldg")
    story = shell.create_entity("IfcBuildingStorey", Name="L1")
    space = shell.create_entity("IfcSpace", Name="Data Hall")
    ifcopenshell.api.run("aggregate.assign_object", shell, relating_object=proj, products=[site])
    ifcopenshell.api.run("aggregate.assign_object", shell, relating_object=site, products=[bldg])
    ifcopenshell.api.run("aggregate.assign_object", shell, relating_object=bldg, products=[story])
    ifcopenshell.api.run("aggregate.assign_object", shell, relating_object=story, products=[space])
    cols_x, cols_y = [3000, 10050, 17250, 24450], [3000, 12000, 21000]
    for cx in cols_x:
        for cy in cols_y:
            create_box(shell, f"Col_{cx}_{cy}", (cx, cy, 1525), (600, 600, 3050), obj_type="Column")
    rows_cfg = {'A':{'y':7200,'cnt':26,'dep':1200}, 'B':{'y':4200,'cnt':21,'dep':1070}, 'C':{'y':16800,'cnt':20,'dep':1200}, 'D':{'y':13800,'cnt':27,'dep':1070}}
    for rid, cfg in rows_cfg.items():
        placed, cx = 0, 1200
        while placed < cfg['cnt']:
            if not any(not (cx+600<=cox-300 or cx>=cox+300) for cox in cols_x):
                create_box(shell, f"Rack_{rid}_{placed+1}", (cx+300, cfg['y'], 1000), (600, cfg['dep'], 2000), obj_type="Rack")
                placed += 1
            cx += 600
    pdus = {'A':(25000,7200),'B':(25000,4200),'C':(25000,16800),'D':(25000,13800)}
    for pid, pos in pdus.items():
        create_box(shell, f"PDU-{pid}", pos, (813, 762, 1959), obj_type="PDU")
    entry_pow, entry_chw = (0, 14000, 2800), (0, 21000, 2600)
    for rid, cfg in rows_cfg.items():
        fy, fx = cfg['y'], 12000
        create_box(shell, f"Feed_Pow_{rid}", (0, (entry_pow[1]+fy)/2, 2800), (100, abs(entry_pow[1]-fy), 147), obj_type="Busway")
        create_box(shell, f"Main_Pow_{rid}", (fx+6000, fy+200, 2800), (12000, 147, 147), obj_type="Busway")
        create_box(shell, f"Feed_Tel_{rid}", (0, (entry_pow[1]+fy)/2, 2800), (100, abs(entry_pow[1]-fy), 127), obj_type="CableTray")
        create_box(shell, f"Main_Tel_{rid}", (fx+6000, fy-200, 2800), (12000, 127, 127), obj_type="CableTray")
        create_box(shell, f"Feed_CW_{rid}", (0, (entry_chw[1]+fy)/2, 2600), (100, abs(entry_chw[1]-fy), 165), obj_type="CHW")
        create_box(shell, f"Main_CW_{rid}", (fx+6000, fy, 2600), (12000, 165, 165), obj_type="CHW")
    shell.write(out_path)

if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv)>1 else "output/model.ifc"
    build_model(out)

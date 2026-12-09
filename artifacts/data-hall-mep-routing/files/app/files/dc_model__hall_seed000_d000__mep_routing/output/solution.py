import ifcopenshell
import numpy as np
import sys

def create_model(out_path):
    model = ifcopenshell.file(schema="IFC4")
    
    # Root setup
    proj = model.create_entity("IfcProject", Name="DC Coord")
    site = model.create_entity("IfcSite", Name="Site")
    bldg = model.create_entity("IfcBuilding", Name="Bldg")
    story = model.create_entity("IfcBuildingStorey", Name="Story")
    
    # Correct Aggregation
    model.create_entity("IfcRelAggregates", RelatingObject=proj, RelatedObjects=[site])
    model.create_entity("IfcRelAggregates", RelatingObject=site, RelatedObjects=[bldg])
    model.create_entity("IfcRelAggregates", RelatingObject=bldg, RelatedObjects=[story])
    
    # Param
    COL_X = [5100, 13500, 21900]
    COL_Y = [0, 3000, 9000, 15000, 21000]
    ROW_Y = [4200, 7200, 9600, 12600, 15000, 18000]
    Z_BASE_CHW, Z_BASE_PWR, Z_BASE_TEL = 2650, 2800, 2800
    DY_CHW, DY_PWR, DY_TEL = 200, 600, -600

    def add_box(name, cls, pos, size):
        w, d, h = size
        anchor = ((pos[0]-w/2)/1000.0, (pos[1]-d/2)/1000.0, pos[2]/1000.0)
        pt = model.create_entity("IfcCartesianPoint", Coordinates=anchor)
        ap = model.create_entity("IfcAxis2Placement3D", Location=pt)
        lp = model.create_entity("IfcLocalPlacement", RelativePlacement=ap)
        
        elem = model.create_entity(cls, Name=name, ObjectPlacement=lp)
        
        prof = model.create_entity("IfcRectangleProfileDef", XDim=w/1000.0, YDim=d/1000.0)
        sol = model.create_entity("IfcExtrudedAreaSolid", SweptArea=prof, Depth=h/1000.0, ExtrudedDirection=(0.0,0.0,1.0))
        
        rep = model.create_entity("IfcProductDefinitionShape")
        rgb = model.create_entity("IfcShapeRepresentation", RepresentationIdentifier="Body", RepresentationType="SweptSolid", Items=[sol])
        rep.Representations = [rgb]
        elem.Representation = rep
        return elem

    def add_pipe(name, cls, start, end, size, zb, dy, tag):
        st = np.array(start); en = np.array(end)
        vec = en - st
        ln = np.linalg.norm(vec)
        ax = vec/ln if ln > 0 else np.array([1.0, 0.0, 0.0])
        
        ast = [st[0], st[1]+dy, st[2]]
        pt = model.create_entity("IfcCartesianPoint", Coordinates=tuple(float(v)/1000.0 for v in ast))
        dp = model.create_entity("IfcCartesianPoint", Coordinates=tuple((ast[0]+ax[0])/1000.0, (ast[1]+ax[1])/1000.0, (ast[2]+ax[2])/1000.0))
        ap = model.create_entity("IfcAxis2Placement3D", Location=pt, Direction=dp)
        lp = model.create_entity("IfcLocalPlacement", RelativePlacement=ap)
        
        elem = model.create_entity(cls, Name=name, ObjectPlacement=lp)
        
        w, h, _ = size
        prof = model.create_entity("IfcRectangleProfileDef", XDim=w/1000.0, YDim=h/1000.0)
        sol = model.create_entity("IfcExtrudedAreaSolid", SweptArea=prof, Depth=ln/1000.0, ExtrudedDirection=(0.0,0.0,1.0))
        
        rep = model.create_entity("IfcProductDefinitionShape")
        rgb = model.create_entity("IfcShapeRepresentation", RepresentationIdentifier="Body", RepresentationType="SweptSolid", Items=[sol])
        rep.Representations = [rgb]
        elem.Representation = rep
        return elem

    # Objects
    for cx in COL_X:
        for cy in COL_Y:
            add_box(f"Col_{cx}_{cy}", "IfcColumn", [cx, cy, 0], [800, 800, 3600])
    
    for i, ry in enumerate(ROW_Y):
        lbl = ROW_LABELS[i]
        for s in range(30):
            add_box(f"Rack_{lbl}_{s+1}", "IfcFurniture", [4500+s*600+300, ry, 0], [600, 1200, 2000])
        add_box(f"PDU_{i+1}", "IfcFurniture", [24000, ry, 0], [800, 800, 2000])

    # MEP
    def route_me(pre, cls, start, tgts, size, zb, dy, tag):
        hub = [1000, 16000, zb]
        add_pipe(f"{pre}_Ent", cls, start, hub, size, zb, dy, tag)
        for idx, t in enumerate(tgts):
            add_pipe(f"{pre}_L_{idx}", cls, hub, [hub[0], t[1], hub[2]], size, zb, dy, tag)
            add_pipe(f"{pre}_B_{idx}", cls, [hub[0], t[1], hub[2]], t, size, zb, dy, tag)

    route_me("CHW", "IfcPipeSegment", [0,16000,Z_BASE_CHW], [[23000,y,Z_BASE_CHW] for y in ROW_Y], [163,163,0], Z_BASE_CHW, DY_CHW, "CHW")
    route_me("PWR", "IfcCableTraySegment", [0,21000,Z_BASE_PWR], [[24000,y,Z_BASE_PWR] for y in ROW_Y], [128,147,0], Z_BASE_PWR, DY_PWR, "PWR")
    route_me("TEL", "IfcCableTraySegment", [0,21000,Z_BASE_TEL], [[23000,y,Z_BASE_TEL] for y in ROW_Y], [683,127,0], Z_BASE_TEL, DY_TEL, "TEL")

    model.write(out_path)

if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "output/model.ifc"
    create_model(out)

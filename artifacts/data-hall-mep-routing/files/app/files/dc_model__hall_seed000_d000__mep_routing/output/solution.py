import sys
import numpy as np
import ifcopenshell
import ifcopenshell.api

def get_rotation_axes(vec):
    z_prime = np.array(vec) / np.linalg.norm(vec)
    z_global = np.array([0.0, 0.0, 1.0])
    if np.abs(np.dot(z_prime, z_global)) > 0.99:
        x_prime = np.array([1.0, 0.0, 0.0])
        y_prime = np.cross(z_prime, x_prime)
        if np.linalg.norm(y_prime) < 1e-6:
            x_prime = np.array([0.0, 1.0, 0.0])
            y_prime = np.cross(z_prime, x_prime)
    else:
        x_prime = np.cross(z_global, z_prime)
        x_prime /= np.linalg.norm(x_prime)
        y_prime = np.cross(z_prime, x_prime)
    return x_prime, y_prime

def setup_spatial_structure(model):
    unit = model.create_entity('IfcUnitAssignment', Units=[
        model.create_entity('IfcSiUnit', UnitType='LENGTHUNIT', Name='METRE')
    ])
    project = model.create_entity('IfcProject', GlobalId=ifcopenshell.guid.new(), Name='DataHallProject')
    site = model.create_entity('IfcSite', GlobalId=ifcopenshell.guid.new(), Name='DataHallSite')
    building = model.create_entity('IfcBuilding', GlobalId=ifcopenshell.guid.new(), Name='DataHallBuilding')
    storey = model.create_entity('IfcBuildingStorey', GlobalId=ifcopenshell.guid.new(), Name='MainFloor')
    space = model.create_entity('IfcSpace', GlobalId=ifcopenshell.guid.new(), Name='DataHallSpace')
    ifcopenshell.api.run('aggregate.assign_object', model, relating_object=project, products=[site])
    ifcopenshell.api.run('aggregate.assign_object', model, relating_object=site, products=[building])
    ifcopenshell.api.run('aggregate.assign_object', model, relating_object=building, products=[storey])
    ifcopenshell.api.run('aggregate.assign_object', model, relating_object=storey, products=[space])
    
    world_cs = model.create_entity('IfcAxis2Placement3D', Location=model.create_entity('IfcCartesianPoint', Coordinates=(0.0, 0.0, 0.0)))
    ctx = model.create_entity('IfcGeometricRepresentationContext', ContextIdentifier='LocalContext', ContextType='CoordSystem', CoordinateSpaceDimension=3, Precision=1e-5, WorldCoordinateSystem=world_cs)
    
    proj_pt = model.create_entity('IfcCartesianPoint', Coordinates=(0.0, 0.0, 0.0))
    proj_ap = model.create_entity('IfcAxis2Placement3D', Location=proj_pt)
    proj_lp = model.create_entity('IfcLocalPlacement', proj_ap) # Absolute Root
    
    site_pt = model.create_entity('IfcCartesianPoint', Coordinates=(0.0, 0.0, 0.0))
    site_ap = model.create_entity('IfcAxis2Placement3D', Location=site_pt)
    site_lp = model.create_entity('IfcLocalPlacement', site_ap, proj_lp)
    site.ObjectPlacement = site_lp
    
    bldg_pt = model.create_entity('IfcCartesianPoint', Coordinates=(0.0, 0.0, 0.0))
    bldg_ap = model.create_entity('IfcAxis2Placement3D', Location=bldg_pt)
    bldg_lp = model.create_entity('IfcLocalPlacement', bldg_ap, site_lp)
    building.ObjectPlacement = bldg_lp
    
    stry_pt = model.create_entity('IfcCartesianPoint', Coordinates=(0.0, 0.0, 0.0))
    stry_ap = model.create_entity('IfcAxis2Placement3D', Location=stry_pt)
    stry_lp = model.create_entity('IfcLocalPlacement', stry_ap, bldg_lp)
    storey.ObjectPlacement = stry_lp
    
    spce_pt = model.create_entity('IfcCartesianPoint', Coordinates=(0.0, 0.0, 0.0))
    spce_ap = model.create_entity('IfcAxis2Placement3D', Location=spce_pt)
    spce_lp = model.create_entity('IfcLocalPlacement', spce_ap, stry_lp)
    space.ObjectPlacement = spce_lp
    
    profile = model.create_entity('IfcRectangleProfileDef', ProfileType='AREA', XDim=27.0, YDim=21.0)
    direction = model.create_entity('IfcDirection', DirectionRatios=(0.0, 0.0, 1.0))
    solid = model.create_entity('IfcExtrudedAreaSolid', SweptArea=profile, Depth=3.6, ExtrudedDirection=direction)
    rep = model.create_entity('IfcShapeRepresentation', ContextOfItems=ctx, RepresentationIdentifier='Body', RepresentationType='SweptSolid', Items=[solid])
    space.Representation = model.create_entity('IfcProductDefinitionShape', Representations=[rep])
    return storey, ctx, spce_lp

def create_solid_element(model, cls, name, pos, size, ctx, base_lp, pset_data=None):
    loc_pt = model.create_entity('IfcCartesianPoint', Coordinates=(pos[0]/1000.0, pos[1]/1000.0, pos[2]/1000.0))
    rel_placement = model.create_entity('IfcAxis2Placement3D', Location=loc_pt)
    local_placement = model.create_entity('IfcLocalPlacement', rel_placement, base_lp)
    element = model.create_entity(cls, GlobalId=ifcopenshell.guid.new(), Name=name)
    element.ObjectPlacement = local_placement
    profile = model.create_entity('IfcRectangleProfileDef', ProfileType='AREA', XDim=size[0]/1000.0, YDim=size[1]/1000.0)
    direction = model.create_entity('IfcDirection', DirectionRatios=(0.0, 0.0, 1.0))
    solid = model.create_entity('IfcExtrudedAreaSolid', SweptArea=profile, Depth=max(size[2], 1)/1000.0, ExtrudedDirection=direction)
    rep = model.create_entity('IfcShapeRepresentation', ContextOfItems=ctx, RepresentationIdentifier='Body', RepresentationType='SweptSolid', Items=[solid])
    element.Representation = model.create_entity('IfcProductDefinitionShape', Representations=[rep])
    if pset_data:
        for pset_name, props in pset_data.items():
            pset = ifcopenshell.api.run('pset.add_pset', model, product=element, name=pset_name)
            for p_name, p_val in props.items():
                ifcopenshell.api.run('pset.edit_pset', model, pset=pset, properties={p_name: p_val})
    return element

def create_mep_segment(model, name, p1, p2, radius, ctx, base_lp, pset_data=None):
    v = np.array(p2) - np.array(p1)
    length = np.linalg.norm(v)
    loc_pt = model.create_entity('IfcCartesianPoint', Coordinates=(p1[0]/1000.0, p1[1]/1000.0, p1[2]/1000.0))
    if length > 0:
        ax, ref = get_rotation_axes(v)
        axis_dir = model.create_entity('IfcDirection', DirectionRatios=tuple(float(x) for x in ax))
        ref_dir = model.create_entity('IfcDirection', DirectionRatios=tuple(float(x) for x in ref))
        rel_placement = model.create_entity('IfcAxis2Placement3D', Location=loc_pt, Axis=axis_dir, RefDirection=ref_dir)
    else:
        rel_placement = model.create_entity('IfcAxis2Placement3D', Location=loc_pt)
    local_placement = model.create_entity('IfcLocalPlacement', rel_placement, base_lp)
    element = model.create_entity('IfcBuildingElementProxy', GlobalId=ifcopenshell.guid.new(), Name=name)
    element.ObjectPlacement = local_placement
    profile = model.create_entity('IfcCircleProfileDef', ProfileType='AREA', Radius=radius/1000.0)
    direction = model.create_entity('IfcDirection', DirectionRatios=(0.0, 0.0, 1.0))
    solid = model.create_entity('IfcExtrudedAreaSolid', SweptArea=profile, Depth=max(length, 1)/1000.0, ExtrudedDirection=direction)
    rep = model.create_entity('IfcShapeRepresentation', ContextOfItems=ctx, RepresentationIdentifier='Body', RepresentationType='SweptSolid', Items=[solid])
    element.Representation = model.create_entity('IfcProductDefinitionShape', Representations=[rep])
    if pset_data:
        for pset_name, props in pset_data.items():
            pset = ifcopenshell.api.run('pset.add_pset', model, product=element, name=pset_name)
            for p_name, p_val in props.items():
                ifcopenshell.api.run('pset.edit_pset', model, pset=pset, properties={p_name: p_val})
    return element

def solve():
    out_path = sys.argv[1] if len(sys.argv) > 1 else 'output/model.ifc'
    model = ifcopenshell.file(schema='IFC4')
    storey, ctx, base_lp = setup_spatial_structure(model)
    ROW_Y = [3000, 5400, 8400, 10800, 13800, 16800]
    RX_START, RX_END = 4300, 22700
    Z_TELECOM, Z_POWER, Z_WATER = 3250, 2700, -450
    FEED_X = 0
    DIST_X = RX_START - 500
    
    create_solid_element(model, 'IfcSlab', 'AccessFloor', (0, 0, -900), (27000, 21000, 900), ctx, base_lp)
    create_solid_element(model, 'IfcSlab', 'CeilingSlab', (0, 0, 3600), (27000, 21000, 200), ctx, base_lp)
    for cx in [5400, 13800, 22200]:
        for cy in [9600, 18600]:
            create_solid_element(model, 'IfcColumn', f'Col_{cx}_{cy}', (cx-300, cy-300, 0), (600, 600, 3600), ctx, base_lp)
    for r_idx, y in enumerate(ROW_Y):
        label = ['A','B','C','D','E','F'][r_idx]
        for n in range(23):
            x = RX_START + n * ((RX_END-RX_START)//23)
            rack = create_solid_element(model, 'IfcFurniture', f'Rack_{label}_{n}', (x, y-600, 0), (600, 1200, 2000), ctx, base_lp, {'Pset_DCM_Rack': {'Name': 'Rack', 'Facing': 'UserDefined'}})
            rack.PredefinedType = 'USERDEFINED'; rack.ObjectType = 'Rack'
    for r_idx, y in enumerate(ROW_Y):
        create_solid_element(model, 'IfcBuildingElementProxy', f'PDU-{r_idx+1:02d}', (23000, y-400, 0), (762, 813, 1959), ctx, base_lp)
    for cx, cy in [(1500, 0), (8000, 0), (15000, 0), (24000, 0)]:
        create_solid_element(model, 'IfcBuildingElementProxy', 'CRAH_Peri', (cx, cy, 0), (1200, 900, 2000), ctx, base_lp)
    for sx in range(1500, 27000, 3000):
        for sy in range(1500, 21000, 3000):
            create_solid_element(model, 'IfcBuildingElementProxy', 'SprinkHead', (sx-10, sy-10, 3575), (20, 20, 25), ctx, base_lp)

    services = [('Telecom', Z_TELECOM, 300, 10800), ('Power', Z_POWER, 100, 11100), ('Water', Z_WATER, 85.4, 10800)]
    for name, z, rad, fy in services:
        pset_name, props = f'Pset_DCM_{name}', {'Elevation': z}
        create_mep_segment(model, f'{name}_Feed', (FEED_X, fy, z), (DIST_X - rad, fy, z), rad, ctx, base_lp, {pset_name: props})
        spine_ymin, spine_ymax = min(ROW_Y), max(ROW_Y)
        create_mep_segment(model, f'{name}_Spine', (DIST_X, spine_ymin, z), (DIST_X, spine_ymax, z), rad, ctx, base_lp, {pset_name: props})
        for y in ROW_Y:
            create_mep_segment(model, f'{name}_Row_{y}', (DIST_X + rad, y, z), (RX_END, y, z), rad, ctx, base_lp, {pset_name: props})
        if name == 'Water':
            for cx, cy in [(1500, 0), (8000, 0), (15000, 0), (24000, 0)]:
                create_mep_segment(model, f'Water_Loop_{cx}', (DIST_X, ROW_Y[0], z), (cx, cy, z), rad, ctx, base_lp, {pset_name: props})

    model.write(out_path)

if __name__ == '__main__':
    solve()

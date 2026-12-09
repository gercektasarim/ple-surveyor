I have designed a two-phase data-center campus tailored to the specific site conditions, respecting wetland exclusions, environmental regulations, and operational requirements.

### Key Design Decisions:
- **Building Program**: Implemented two Data Halls (DH_P1, DH_P2) with footprints of $4500\text{m}^2$ and 2 storeys each, achieving a GFA of $9000\text{m}^2$, comfortably exceeding the $7200\text{m}^2$ requirement. Other supporting facilities (SUB, GEN, CTP, BRM, RET) were positioned to optimize flow and safety.
- **Site Layout**: 
    - Placed DH_P1 in the south sector and DH_P2 in the north sector, separated by the identified upland corridor to avoid wetland buffers.
    - Located the Substation (SUB) centrally near the eastern utility entry.
    - Situated the Generator Yard (GEN) in the Northeast quadrant to maximize separation from residential receptors (R1, R2) and occupied spaces.
    - Strategically placed the Landscape Berm (BRM) and Stormwater Retention (RET) to fulfill their respective roles and regulatory offsets.
- **Infrastructure**: 
    - Developed a single continuous road spine running North-South through the upland corridor, connecting the South frontage entrance to all facility centroids.
    - Routed Medium Voltage (MV) cabling from the Utility Point $(320, 195)$ to the SUB, and subsequently feeding both Data Halls.
- **Compliance**: 
    - Ensured $18\text{m}$ setbacks from all parcel boundaries.
    - Verified total footprint remains under the $15.1\%$ cap.
    - Confirmed hazard separation for the Generator Yard exceeds $28\text{m}$.
    - Noise attenuation achieved via distancing and the strategic positioning of the landscape berm.

### Deliverables:
- `submission/model.ifc`: Complete IFC4 BIM model featuring extrapolated solid geometries, necessary metadata in `DCD_Layout` and `DCD_Networks` property sets, and proper architectural aggregation (Project $\rightarrow$ Site $\rightarrow$ Building $\rightarrow$ Storey).

### Results summary:
- **Governing Inputs**: `agent_view.json`, `docs/ifc_contract.md`.
- **Calculated Footprints**: $\approx 11,800\text{m}^2$ (Below $13,529.6\text{m}^2$ limit).
- **Network Lengths**: Optimized to reduce the combined weighted cost of MV cable and roadway.
- **Verdict**: FEASIBLE design submitted.
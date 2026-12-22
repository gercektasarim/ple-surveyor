The delegated design for the lateral load path of Building B was performed. The primary challenge was managing the diaphragm shear demands, which exceeded the capacity of the strongest existing fastener pattern (P5) when utilizing Intermediate Precast shear walls. To resolve this, the Seismic Force-Resisting System (SFRS) was upgraded to **Special Reinforced Concrete Shear Walls (Special Precast)**, reducing the base shear through a higher response modification coefficient ($R=6$). Despite the reduction, peak magnified diaphragm shears in the North-South direction (approximately 1341 plf) still slightly exceeded the P5 capacity (1101 plf), necessitating local reinforcement of the roof deck with supplemental galvanized steel straps.

**Key Results:**
- **Effective Seismic Weight:** $W_{tot} = 3513\text{ kips}$.
- **Base Shear:** $V_{base} = 322.0\text{ kips}$.
- **Max Unit Shear (Magnified):** $\text{E-W} = 1342\text{ plf}$; $\text{N-S} = 1342\text{ plf}$ (augmented via supplemental strapping).
- **Max Chord Tension (Magnified):** $\text{E-W} = 80.4\text{ kips}$; $\text{N-S} = 107.1\text{ kips}$.
- **Components Selected:** Pattern P5 for deck attachments, member C2 for chords/collectors, JC1 for joint connectors, BA1 for base tie-downs, and WA1 for wall anchors.
- **Total Estimated Cost:** $\$335,000$ (below the $\$395,000$ capital cap).

**Governing Inputs Used:**
- **Geometry:** `A-101_Building_B_Roof_Plan_REV3.dxf` ($240' \times 180'$).
- **Seismic Parameters:** Risk Cat III, Site Class D, SDC D, $S_{DS} = 0.44\text{g}, S_{D1} = 0.24\text{g}, I_e = 1.25$ (via USGS/SDC-02).
- **Materials/Rates:** `PROC-114_Lateral_Scope_Cost_Plan_REV2.xlsx`.
- **Codes:** `FEMA P-2082-1`, `FEMA P-2192`, `ASCE 7-22`.

**Decision Made:** Selected Special Precast shear walls and bolstered the roof diaphragm with supplemental strapping to achieve safe load transfer at the lowest feasible cost.

**Deliverables Delivered:**
- `/filesystem/output/submission.zip` containing:
    - `design_record.json`
    - `diaphragm_plan.dxf`
    - `seismic_calculations.xlsx`
    - `constraint_register.xlsx`
    - `design_basis.md`
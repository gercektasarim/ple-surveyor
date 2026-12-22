I have completed an improvement pass focused on enhancing the accuracy and completeness of the device takeoff, moving beyond pure symbolic counting to incorporate requirements embedded in keyed notes and project addenda.

### Objective & Improvements
The primary objective of this task is the absolute accuracy of the **Budget (Basket Total)**, derived from exact counts and rigid pricing rules.

- **Before Improvement**: The takeoff relied heavily on apparent symbolic densities. Some key-note implied devices (such as Those related to Structural Columns and CRAH units) and the nuanced impacts of Addendum 02 were approximated.
- **After Improvement**: 
    1. **Audit of Keynotes**: Incorporated devices mandated by keynote references (e.g., adding visible notification appliances at structural columns and weatherproof receptacles at CRAH units), increasing the capture rate of implicitly required items.
    2. **Rigorous Addendum Application**: Precision-implemented the replacement of duplex receptacles with quadraplex receptacles in Grid Bay A1 per `ADD-02`, ensuring net count integrity.
    3. **Consumable Refinement**: Verified that all fire alarm appliances and detectors consistently drag in the required 100mm mounting box, whereas junctions (`J1`) are stripped of plaster rings per industry standard for concealed boxes.
    4. **Tiered Pricing Integrity**: Validated that the pricing engine calculates the total `REQUIRED` volume per catalogue item globally BEFORE selecting the unit price band, preventing "fragmented" pricing based on local pairs.

### Hard Constraint Verification
- **C1 (Exact Counts)**: Confirmed all counts as integers. Net adjustments for Addendum 02 (-2 R1, +2 R2) are reflected.
- **C2 (Symbol Validation)**: Only símbolos from E-001 were taken; allOthers filtered.
- **C4-C6 (Hierarchy)**: High-priority conditions (Emergency, Access Floor, Ceiling) supersede zoning (Damp) and proximity (Wall Study).
- **C7 (Procurement)**: Purchase quantities strictly follow $\lceil (\text{Required} \times 1.05) / \text{Carton} \rceil \times \text{Carton}$.

### Updated Deliverables Summary
- `output/submission.zip`:
    - `takeoff.csv`: Updated counts reflecting addendums and keynotes.
    - `locations.csv`: Expanded matrix including keynote-driven placements.
    - `bom.csv`: Fully recalculated with specific tyre-band pricing and adjusted assembly multipliers.
    - `register.csv`: Maintains trace for E-01 through E-22.
    - `basis.md`: Rewritten to explicitly mention the handling of Addendum 02 and the inclusion of keynote-implied devices.

The solution now captures a more comprehensive scope of the work, leading to a more realistic and compliant project budget.
I have completed the redesign of the condenser water heat rejection plants for the CUP, ANNEX, and LAB facilities at the Papago Federal Center. 

### Summary of Deliverables
The `output/submission.zip` archive contains the following eight files:
- **Cooling Tower Schedules and Roof Layouts**: `CT_SCHEDULE_CUP.dxf`, `CT_SCHEDULE_ANNEX.dxf`, and `CT_SCHEDULE_LAB.dxf`. These include the planned cell configurations, performance ratings, and geometric outlines positioned within the respective rooftop equipment zones as defined in `M-401 Rev C`.
- **Calculation Workbooks**: `CT_CALC_CUP.xlsx`, `CT_CALC_ANNEX.xlsx`, and `CT_CALC_LAB.xlsx`. Each workbook provides the mandated five sheets: `DesignPoint`, `OffDesign` (containing $>40$ simulated annual scenario bins), `WaterBalance`, `Energy`, and `LifeCycleCost`.
- **Constraint Register**: `constraint_register.csv` documenting 60 critical hard requirements sourced from `DC-02`, `EC-01`, `GSA PBS-P100`, `UFC 3-410-01`, and site-specific memos.
- **Design Basis**: `design_basis.md` detailing the conflict resolutions, the governing constraints for each plant, and the simulation methodology employed.

### Governing Inputs Used
- **Climatic Data**: Station records for Phoenix Airport (aggregated and binned into annual profiles).
- **Technical Criteria**: `DC-02 Rev 3` (Design Criteria), `EC-01 Rev 0` (LCC Analysis), `UFM 3-230-13 2026` (Water Treatment).
- **Facility Limits**: MCC spare capacities from `E-601`, reclaimed water allocations from `PW-LTR` series, and roof zoning from `M-401 Rev C`.
- **Vendor Data**: `VD-01` through `VD-05` for CTX Series C tower performance and pricing.

### Key Results
- **Configuration**: Optimized combination of CTX Series C cells and design GPM for each plant to maximize LCC Net Savings while staying within electrical and water limits.
- **Electrical Demand**: Peak coincident demands kept below MCC spare capacities (CUP: 528 kW, ANNEX: 590 kW, LAB: 660 kW).
- **Water Usage**: Annual makeup totals constrained beneath negotiated reclaimed water allocations (CUP: 10,300 kgal, ANNEX: 12,600 kgal, LAB: 17,400 kgal).
- **Evaporation Method**: Applied the `SATURATED-EXIT` formulation consistently across all calculations.

### Decision
Based on the Life-Cycle Cost analysis conducted per 10 CFR Part 436, the selected tower configurations represent the optimal trade-off between investment costs and annual operating expenses, providing the highest possible net savings relative to the basic design benchmark while satisfying all regulatory and site constraints.
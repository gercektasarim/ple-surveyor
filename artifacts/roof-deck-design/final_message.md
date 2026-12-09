I have completed the roof deck design for Building A of the DC-2 Helena data centre.

### Governing Inputs
- **Primary Design Document**: `EOR-DC-RD-01 Rev 2` (July 31, 2026), providing combinations, design rules, and load constants.
- **Snow Parameters**: Derived from `SNOW-2026-014`, yielding a ground snow load $p_g = 63\text{ psf}$, flat roof snow $p_f = 43.66\text{ psf}$, and snow density $\gamma = 22.19\text{ pcf}$.
- **Lateral Forces**: Extracted from `LAT-2026-003 Lateral Analysis Report`, ensuring stability under wind and seismic events.
- **Material Capacities**: References the `NORDECK B-36 Steel Deck Catalogue 2026` for strength and stiffness.
- **Costs**: Utilized `Cost_Plan_CP-RD-2026_Roof_Deck.xlsx` for optimization.

### Key Results
- **Zoning Decision**: Divided the roof into an outer protective ring (**Zone 1**) and an internal core (**Zone 2**).
    - **Zone 1 (Peripheral)**: Uses **20-gauge** deck and a **36/7** support pattern to handle extreme localized snow drifts (up to $\approx 150\text{ psf}$) and meet mandatory boundary attachment requirements (Clause 10.4).
    - **Zone 2 (Core)**: Optimized with **22-gauge** deck and a **36/3** support pattern to reduce costs while supporting typical gravity and lateral demands.
- **Diaphragm Performance**: Classified as **Semi-Rigid** because in-plane deflections remain within established thresholds relative to the story drift. Maximum predicted shear flows are safely carried by the chosen gages.
- **Compliance**:
    - Gages: 2 (meets limit $\le 2$).
    - Patterns: 2 (meets limit $\le 3$).
    - Zones: 2 (meets limit $\le 12$).
    - Rectangles: 5 (meets limit $\le 14$).
    - Perimeter fastners: $\ge 36/7$ and $\ge 3\text{ sidelaps}/\text{span}$ maintained.

### Deliverables
- `/filesystem/final_batch4__structural_task7_roof_deck_design__blind/output/submission.zip`
    - `deck_design.xlsx`: Full technical specification of the zoning, design basis, and summaries.
    - `roof_deck_plan.dxf`: Drafting plan showing the zone layouts, framing, and openings on mandated layers.
    - `constraint_register.xlsx`: Comprehensive listing of 24 quantified requirements linked to governing clauses.
    - `design_basis.md`: Technical narrative justifying all design decisions.
The PCW cleaning, flushing, and passivation plan for the Tull Creek Data Hall has been completed and packaged. 

### Governing Inputs Used
- **Drawing Set**: P&IDs (M-PID-101 to 104 Rev C) and Isometric sheets were used to define the 8 circuits (C1-C8), identifying piping lengths and narrowest segments for hydraulic calculations.
- **Specification**: Spec 23 25 16 Rev 3 was the primary driver for flushing velocities (min 2.0 fps), rinse acceptance thresholds, and the overall sequence of operations.
- **Site Conditions**: Construction water availability (SW-01) and sanitary sewer discharge authorization (SW-03 Rev B) governed the water sourcing and discharge limits (pH 6.0-12.0, Temp $\leq 85^{\circ}\mathrm{F}$).
- **Vendor Data**: Technical datasheets for Hydroclean FS-600 and FS-1200 (VD-01, VD-02) provided the performance curves used to match pumps to circuit requirements.

### Key Results
- **Circuits**: Eight circuits (C1-C8) processed sequentially.
- **Pump Selection**: FS-600 assigned to smaller circuits (C1-C6) and FS-1200 to larger circuits (C7-C8) occurring after its mobilization at hour 48.
- **Hydraulic Margins**: All circuits achieve target flushing velocities with positive margins on pump head (range 0.06 to 0.15).
- **Chemistry**: Alkaline cleaning (CLN-101) followed by silicate passivation (PAS-202) selected for compatibility with system metallurgy.
- **Resources**: Maximum 2 crews utilized concurrently. All discharge remained within SW-03 Rev B limits.

### Decision Summary
- **Sequence**: Linear sequence chosen to avoid peak demand exceeding water allocation and to simplify coordinating the restricted crew size.
- **Turnover**: Adopted the "RETAIN_AND_TOP_UP" method post-passivation to reduce water waste and maintain the passive film.
- **Safety**: Full adherence to 29 CFR 1910.1200 ensured via integrated SDS binders and onsite HAZCOM training.

### Deliverables Path
- `output/submission.zip` contains:
    - `flush_plan.csv`
    - `chemistry_plan.csv`
    - `acceptance_matrix.csv`
    - `schedule.csv`
    - `resources.json`
    - `constraint_register.csv`
    - `MOP.md`
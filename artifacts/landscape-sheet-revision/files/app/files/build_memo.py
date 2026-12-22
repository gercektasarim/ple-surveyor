from docx import Document
from docx.shared import Pt
from docx.enum.text import WD_ALIGN_PARAGRAPH

def create_memo():
    doc = Document()

    # Style adjustments
    style = doc.styles['Normal']
    font = style.font
    font.name = 'Arial'
    font.size = Pt(11)

    # Header
    header = doc.add_paragraph()
    header.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = header.add_run('MEMORANDUM')
    run.bold = True
    run.font.size = Pt(14)

    # Metadata
    meta = doc.add_paragraph()
    meta.add_run('DATE: ').bold = True
    meta.add_run('October 31, 2026\n')
    meta.add_run('TO: ').bold = True
    meta.add_run('Callaway Land Partners (Attn: Garrett Nokes)\n')
    meta.add_run('FROM: ').bold = True
    meta.add_run('Sundial Engineering & Survey\n')
    meta.add_run('SUBJECT: ').bold = True
    meta.add_run('Integration of Phase 3 L-4 Street Tree Revisions for 11/30 Resubmittal')

    doc.add_paragraph() # Spacer

    # Commitment Paragraph
    para1 = doc.add_paragraph()
    para1.add_run('Yes, we can commit to incorporating the L-4 street tree revisions into the official resubmittal package for delivery to Dale Yeoman at Clark County Public Works by November 30, 2026. By executing these modifications as clerical redlines against the existing geometry, we can easily accommodate the requested increase in biomass while preserving the overarching project schedule and protecting the target December 18 recordation date.')

    # Justification
    doc.add_heading('Schedule Feasibility', level=2)
    just_para = doc.add_paragraph()
    just_para.add_run('Our current resubmittal tracker establishes an internal completion deadline of November 22, 2026, for all revised sheets and matrices. Given that we are initiating these changes today, October 31, we have a 22-day window to perform the drafting and calculations. This providing significant buffer for the subsequent quality control and principal review phases preceding the formal agency transmission.')

    # Process Section
    doc.add_heading('Implementation Prerequisites', level=2)
    seq_para = doc.add_paragraph()
    seq_para.add_run('To fulfill the L-4 mandate (increasing tree count from 58 to 208 to satisfy the standard of one tree per 20 linear feet for 4,160 linear feet of frontage), the following high-priority sequence will be followed:')
    
    steps = [
        'Graphical Redistribution: Adding approximately 150 trees to the layouts on Sheets L-2 through L-4, verifying that all additions honor the mandatory 10-foot street/curb setback requirement.',
        'Tabular Reconciliation: Synchronizing the Master Plant Schedule on Sheet L-1 to ensure the plotted symbol count perfectly aligns with the tabulated quantities.',
        'Irrigation Model Update: Feeding the finalized plant counts into the irrigation demand worksheet to produce the revised Annual Irrigation Demand required by the agency.',
        'Integrated Quality Control: Performing a final cross-check between L-1, L-2, L-3, and L-4 to eliminate discrepancies prior to certification.',
        'Professional Certification: Obtaining the required seals from the Landscape Architect of Record for the entire landscape set (L-1 through L-4).'
    ]
    
    for step in steps:
        p = doc.add_paragraph(style='List Bullet')
        p.add_run(step)

    # Resolution of L-2
    doc.add_heading('Administrative Simplification', level=2)
    resolve_para = doc.add_paragraph()
    resolve_para.add_run('Furthermore, the ability to expedite these changes is bolstered by the legal clarification provided by Adrienne Vogel, Esq., confirming that the nonfunctional turf prohibitions do not apply to the subject zoning. Closing the L-2 turbidity issue ensures that project resources are dedicated exclusively to the graphical and computational updates for street tree compliance, eliminating the risk of delays caused by complex turf conversion planning.')

    # Save
    doc.save('output/memo_to_callaway.docx')

if __name__ == '__main__':
    create_memo()

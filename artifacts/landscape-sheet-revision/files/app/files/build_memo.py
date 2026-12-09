from docx import Document
from docx.shared import Pt
from docx.enum.text import WD_ALIGN_PARAGRAPH

def create_memo():
    doc = Document()
    
    # Basic Style settings
    style = doc.styles['Normal']
    style.font.name = 'Arial'
    style.font.size = Pt(11)
    
    # Header
    header = doc.add_paragraph()
    header.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = header.add_run("MEMORANDUM")
    run.bold = True
    run.font.size = Pt(14)
    
    doc.add_paragraph("\n")
    
    # To/From/Date/Subject
    fields = [
        ("TO:", "Callaway Land Partners"),
        ("FROM:", ""), # Left empty for signature, or generic
        ("DATE:", "October 31, 2026"),
        ("SUBJECT:", "Assessment of L-4 Street Tree Revisions and 11/30 Resubmittal Commitment")
    ]
    
    for label, value in fields:
        p = doc.add_paragraph()
        run_label = p.add_run(label)
        run_label.bold = True
        p.add_run(f" {value}")
        
    doc.add_paragraph("\n")
    
    # Executive Summary (First Paragraph)
    summary = doc.add_paragraph()
    summary.add_run("Yes, we can commit to the November 30, 2026 resubmittal date for the inclusion of the L-4 street tree revisions. ").bold = True
    summary.add_run("Following a review of the current landscape sheets and the resubmittal tracker, we have determined that the remaining timeline allows for the necessary design updates and quality control processes prior to the target submittal date.")
    
    doc.add_paragraph("\n")
    
    # Findings Section
    findings_head = doc.add_heading("Comparison of Street Tree Requirements", level=1)
    findings_para = doc.add_paragraph()
    findings_para.add_run("According to the Clark County Public Works first-round comment (Item L-4), street frontage planting must be provided at a rate of one tree per 20 linear feet. Based on the cited frontage of 4,160 linear feet, a total of 208 trees are required for the project. ")
    findings_para.add_run("Our review of the current landscape sheets (specifically the Plant Schedule on Sheet L-1 and the Frontage Summary on Sheet L-2 of the DSR Ph3 Landscape set) confirms that only 58 trees are currently shown. Consequently, 150 additional trees must be added to the design to achieve compliance.")
    
    doc.add_paragraph("\n")
    
    # Prerequisites Section
    prereqs_head = doc.add_heading("Required Prior Actions", level=1)
    prereq_intro = doc.add_paragraph("Before the resubmittal package can be finalized, the following items must be completed:")
    
    items = [
        "Receipt of revised landscape sheets (L-1 through L-4) from Ocotillo Landscape Studio documenting the addition of the required 150 street trees (208 total).",
        "Provision of a revised annual irrigation demand worksheet accounting for the increased tree count.",
        "Execution of professional seals on sheets L-1 through L-4 by the Landscape Architect of Record, Bea Cortland, PLA."
    ]
    for item in items:
        doc.add_paragraph(item, style='List Bullet')

    doc.save("output/memo_to_callaway.docx")

if __name__ == "__main__":
    create_memo()

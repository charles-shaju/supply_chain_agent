import openpyxl
from openpyxl.styles import PatternFill
from schemas import OptimizationPlan

def export_to_excel(
    plan: OptimizationPlan,
    destination_pin_code: str,
    output_file="Sourcing_Report.xlsx",
    oos_file="OOS_Watchlist.xlsx",
):
    # Create Main Report
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sourcing Plan"
    
    ws.append(["Destination PIN Code", destination_pin_code])
    ws.append([
        "Part Number", "Description", "Quantity", "Vendor", "Unit Price (INR)",
        "Total Price (INR)", "Availability Status", "Confidence", "Purchase Link",
    ])
    red_fill = PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid")

    for q in plan.selected_quotes + plan.review_quotes:
        description = q.matched_title
        if q.pack_size > 1:
            description += f" (pack of {q.pack_size})"
        row = [
            q.part_name,
            description,
            q.required_quantity,
            q.vendor_name,
            q.unit_price,
            (
                (q.purchase_total or q.unit_price * q.required_quantity)
                if q.spec_confidence == "High"
                else None
            ),
            (
                "In Stock"
                if q.spec_confidence == "High"
                else "Specification Review"
            ),
            q.spec_confidence,
            q.url,
        ]
        ws.append(row)

    ws.append([])
    ws.append(["Total Item Cost (INR)", plan.total_item_cost])
    ws.append(["Component Cost Total (INR)", plan.total_item_cost])
    
    wb.save(output_file)

    # Create OOS Watchlist File
    wb_oos = openpyxl.Workbook()
    ws_oos = wb_oos.active
    ws_oos.title = "OOS Tracker"
    ws_oos.append(["Part Name", "Required Specs", "Status"])

    for oos in plan.out_of_stock_items:
        row = [
            oos.part_name,
            oos.specs,
            "No high-confidence in-stock match found",
        ]
        ws_oos.append(row)
        # Highlight OOS entries in red
        for cell in ws_oos[ws_oos.max_row]:
            cell.fill = red_fill

    wb_oos.save(oos_file)
import openpyxl
from openpyxl.styles import PatternFill
from schemas import OptimizationPlan

def export_to_excel(plan: OptimizationPlan, output_file="Sourcing_Report.xlsx", oos_file="OOS_Watchlist.xlsx"):
    # Create Main Report
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sourcing Plan"
    
    ws.append(["Part Name", "Vendor", "Unit Price (INR)", "Stock Status", "Confidence", "Product URL"])
    red_fill = PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid")

    for q in plan.selected_quotes:
        row = [q.part_name, q.vendor_name, q.unit_price, "In Stock" if q.in_stock else "Out of Stock", q.spec_confidence, q.url]
        ws.append(row)
    
    wb.save(output_file)

    # Create OOS Watchlist File
    wb_oos = openpyxl.Workbook()
    ws_oos = wb_oos.active
    ws_oos.title = "OOS Tracker"
    ws_oos.append(["Part Name", "Required Specs", "Status"])

    for oos in plan.out_of_stock_items:
        row = [oos.part_name, oos.specs, "Pending Restock"]
        ws_oos.append(row)
        # Highlight OOS entries in red
        for cell in ws_oos[ws_oos.max_row]:
            cell.fill = red_fill

    wb_oos.save(oos_file)
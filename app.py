import asyncio
from io import BytesIO
from uuid import uuid4

from flask import Flask, render_template, request, send_file
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from main import load_bom_items, source_bom


app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024
RESULTS_CACHE = {}


def plan_rows(plan):
    selected_parts = {quote.part_name for quote in plan.selected_quotes}
    rows = [
        {
            "part_number": quote.part_name,
            "description": quote.matched_title,
            "quantity": quote.required_quantity,
            "unit_price": quote.unit_price,
            "total_price": quote.unit_price * quote.required_quantity,
            "availability": "In Stock",
            "vendor": quote.vendor_name,
            "url": quote.url,
            "confidence": quote.spec_confidence,
        }
        for quote in plan.selected_quotes
    ]
    rows.extend(
        {
            "part_number": quote.part_name,
            "description": quote.matched_title,
            "quantity": quote.required_quantity,
            "unit_price": quote.unit_price,
            "total_price": None,
            "availability": "Specification Review",
            "vendor": quote.vendor_name,
            "url": quote.url,
            "confidence": quote.spec_confidence,
        }
        for quote in plan.review_quotes
        if quote.part_name not in selected_parts
    )
    rows.extend(
        {
            "part_number": item.part_name,
            "description": item.specs or "No matching product found",
            "quantity": item.quantity,
            "unit_price": None,
            "total_price": None,
            "availability": "Out of Stock",
            "vendor": "—",
            "url": "",
            "confidence": "—",
        }
        for item in plan.out_of_stock_items
    )
    return rows


def rows_to_excel(rows) -> BytesIO:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Component Results"
    headers = [
        "Part Number",
        "Description",
        "Quantity",
        "Unit Price (INR)",
        "Total Price (INR)",
        "Availability Status",
        "Vendor",
        "Purchase Link",
        "Confidence",
    ]
    sheet.append(headers)
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F4E78")

    for row in rows:
        sheet.append(
            [
                row["part_number"],
                row["description"],
                row["quantity"],
                row["unit_price"],
                row["total_price"],
                row["availability"],
                row["vendor"],
                row["url"],
                row["confidence"],
            ]
        )
        if row["availability"] == "Out of Stock":
            for cell in sheet[sheet.max_row]:
                cell.fill = PatternFill("solid", fgColor="FFC7CE")

    sheet.append([])
    sheet.append(["Component Cost Total (INR)", sum(
        row["total_price"] or 0 for row in rows
    )])
    for column in sheet.columns:
        letter = column[0].column_letter
        sheet.column_dimensions[letter].width = min(
            55, max(14, max(len(str(cell.value or "")) for cell in column) + 2)
        )
    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    return output


@app.get("/")
def index():
    return render_template("index.html", rows=None, error=None)


@app.post("/analyze")
def analyze():
    uploaded = request.files.get("bom")
    if not uploaded or not uploaded.filename:
        return render_template(
            "index.html",
            rows=None,
            error="Choose a CSV or Excel BOM file first.",
        ), 400
    try:
        items = load_bom_items(uploaded)
        plan = asyncio.run(source_bom(items))
        rows = plan_rows(plan)
        result_id = uuid4().hex
        RESULTS_CACHE[result_id] = rows
        return render_template(
            "index.html",
            rows=rows,
            total=sum(row["total_price"] or 0 for row in rows),
            result_id=result_id,
            error=None,
        )
    except Exception as exc:
        return render_template("index.html", rows=None, error=str(exc)), 400


@app.get("/download/<result_id>")
def download(result_id):
    rows = RESULTS_CACHE.get(result_id)
    if rows is None:
        return "This result has expired. Analyze the BOM again.", 404
    try:
        return send_file(
            rows_to_excel(rows),
            as_attachment=True,
            download_name="component-sourcing-results.xlsx",
            mimetype=(
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            ),
        )
    except Exception as exc:
        return f"Could not create the Excel file: {exc}", 400


if __name__ == "__main__":
    import os

    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))

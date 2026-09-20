import asyncio
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from uuid import uuid4

from flask import Flask, render_template, request, send_file
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from main import load_bom_items, source_bom


app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = int(os.getenv("MAX_UPLOAD_BYTES", 10 * 1024 * 1024))
RESULTS_CACHE = {}
JOBS = {}
MAX_BOM_ROWS = int(os.getenv("MAX_BOM_ROWS", "1000"))
JOB_TTL_SECONDS = int(os.getenv("JOB_TTL_SECONDS", "3600"))
RESULT_TTL_SECONDS = int(os.getenv("RESULT_TTL_SECONDS", "3600"))
MAX_CONCURRENT_JOBS = int(os.getenv("MAX_CONCURRENT_JOBS", "1"))
EXECUTOR = ThreadPoolExecutor(max_workers=MAX_CONCURRENT_JOBS)
STATE_LOCK = threading.RLock()
RUNNING_JOBS = 0
logger = logging.getLogger(__name__)


def _cleanup_expired():
    """Bound in-memory state for the single-worker deployment fallback."""
    now = time.monotonic()
    with STATE_LOCK:
        for store, ttl in ((JOBS, JOB_TTL_SECONDS), (RESULTS_CACHE, RESULT_TTL_SECONDS)):
            for key, value in list(store.items()):
                created = value.get("_created", now) if isinstance(value, dict) else now
                if now - created > ttl:
                    store.pop(key, None)


def _cached_rows(result_id):
    entry = RESULTS_CACHE.get(result_id)
    return entry.get("rows") if isinstance(entry, dict) else entry


def _error_id() -> str:
    return uuid4().hex[:12]


def plan_rows(plan):
    selected_parts = {quote.part_name for quote in plan.selected_quotes}

    def description(quote):
        suffix = f" (pack of {quote.pack_size})" if quote.pack_size > 1 else ""
        return f"{quote.matched_title}{suffix}"

    def row_for_quote(quote, availability="In Stock", include_total=True):
        return {
            "part_number": quote.part_name,
            "description": description(quote),
            "quantity": quote.required_quantity,
            "unit_price": quote.unit_price,
            "total_price": (
                quote.purchase_total or quote.unit_price * quote.required_quantity
                if include_total
                else None
            ),
            "availability": availability,
            "vendor": quote.vendor_name,
            "url": quote.url,
            "confidence": quote.spec_confidence,
            "alternatives": [
                {
                    "description": description(alternative),
                    "vendor": alternative.vendor_name,
                    "unit_price": alternative.unit_price,
                    "total_price": alternative.purchase_total
                    or alternative.unit_price * alternative.required_quantity,
                    "url": alternative.url,
                    "confidence": alternative.spec_confidence,
                }
                for alternative in plan.alternatives.get(quote.part_name, [])
            ],
        }
    rows = [row_for_quote(quote) for quote in plan.selected_quotes]
    rows.extend(
        row_for_quote(quote, "Specification Review", include_total=False)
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
        "Vendor",
        "Unit Price (INR)",
        "Total Price (INR)",
        "Availability Status",
        "Confidence",
        "Purchase Link",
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
                row["vendor"],
                row["unit_price"],
                row["total_price"],
                row["availability"],
                row["confidence"],
                row["url"],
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
    global RUNNING_JOBS
    _cleanup_expired()
    uploaded = request.files.get("bom")
    if not uploaded or not uploaded.filename:
        return render_template(
            "index.html",
            rows=None,
            error="Choose a CSV or Excel BOM file first.",
        ), 400
    allowed_extensions = {".csv", ".xlsx", ".xls"}
    extension = os.path.splitext(uploaded.filename)[1].lower()
    if extension not in allowed_extensions:
        return render_template("index.html", rows=None,
                               error="Only CSV or Excel BOM files are supported."), 400
    uploaded.stream.seek(0, os.SEEK_END)
    upload_size = uploaded.stream.tell()
    uploaded.stream.seek(0)
    if upload_size > app.config["MAX_CONTENT_LENGTH"]:
        return render_template("index.html", rows=None,
                               error="The BOM file is too large."), 413
    try:
        items = load_bom_items(uploaded)
        if len(items) > MAX_BOM_ROWS:
            raise ValueError(f"BOM contains too many rows (maximum is {MAX_BOM_ROWS}).")
        job_id = uuid4().hex
        with STATE_LOCK:
            if RUNNING_JOBS >= MAX_CONCURRENT_JOBS:
                return render_template(
                    "index.html", rows=None,
                    error="Another analysis is already running. Please try again shortly.",
                ), 429
            RUNNING_JOBS += 1
            JOBS[job_id] = {"status": "running", "progress": 0,
                            "message": "Starting analysis", "_created": time.monotonic()}

        def run_job():
            def update(done, total):
                with STATE_LOCK:
                    if job_id in JOBS:
                        JOBS[job_id].update(
                            progress=round(done / total * 100),
                            message=f"Completed {done} of {total} components",
                        )
            try:
                plan = asyncio.run(source_bom(items, update))
                rows = plan_rows(plan)
                result_id = uuid4().hex
                with STATE_LOCK:
                    RESULTS_CACHE[result_id] = {"rows": rows, "_created": time.monotonic()}
                    JOBS[job_id].update(status="complete", progress=100, result_id=result_id,
                                        message=(
                                            "No matches found."
                                            if not rows or all(
                                                row["availability"] == "Out of Stock"
                                                for row in rows
                                            )
                                            else "Analysis complete"
                                        ))
            except Exception:
                error_id = _error_id()
                logger.exception("Analysis job %s failed (error %s)", job_id, error_id)
                with STATE_LOCK:
                    JOBS[job_id].update(status="error",
                                        error=f"Analysis failed (reference {error_id}).")
            finally:
                global RUNNING_JOBS
                with STATE_LOCK:
                    RUNNING_JOBS = max(0, RUNNING_JOBS - 1)

        EXECUTOR.submit(run_job)
        return render_template("index.html", rows=None, job_id=job_id, error=None)
    except ValueError as exc:
        return render_template("index.html", rows=None, error=str(exc)), 400
    except Exception:
        error_id = _error_id()
        logger.exception("Upload processing failed (error %s)", error_id)
        return render_template("index.html", rows=None,
                               error=f"Could not read the BOM (reference {error_id})."), 400


@app.get("/progress/<job_id>")
def progress(job_id):
    _cleanup_expired()
    job = JOBS.get(job_id)
    if job is None:
        return {"status": "error", "error": "Analysis job expired."}, 404
    return {key: value for key, value in job.items() if not key.startswith("_")}


@app.get("/results/<result_id>")
def results(result_id):
    _cleanup_expired()
    rows = _cached_rows(result_id)
    if rows is None:
        return "This result has expired. Analyze the BOM again.", 404
    return render_template(
        "index.html",
        rows=rows,
        total=sum(row["total_price"] or 0 for row in rows),
        result_id=result_id,
        error=None,
        job_id=None,
    )


@app.post("/choose/<result_id>/<int:row_index>")
def choose(result_id, row_index):
    _cleanup_expired()
    rows = _cached_rows(result_id)
    if rows is None or row_index < 0 or row_index >= len(rows):
        return {"error": "This result has expired."}, 404
    payload = request.get_json(silent=True) or {}
    alternative_index = payload.get("alternative_index")
    alternatives = rows[row_index].get("alternatives", [])
    if not isinstance(alternative_index, int) or not (
        0 <= alternative_index < len(alternatives)
    ):
        return {"error": "Invalid alternative selection."}, 400
    alternative = alternatives[alternative_index]
    row = rows[row_index]
    previous = {
        "description": row["description"],
        "vendor": row["vendor"],
        "unit_price": row["unit_price"],
        "total_price": row["total_price"],
        "url": row["url"],
    }
    row.update(
        description=alternative["description"],
        vendor=alternative["vendor"],
        unit_price=alternative["unit_price"],
        total_price=alternative["total_price"],
        url=alternative["url"],
    )
    row["alternatives"] = [
        candidate for index, candidate in enumerate(alternatives)
        if index != alternative_index
    ]
    row["alternatives"].append(previous)
    return {
        "row": row,
        "total": sum(item["total_price"] or 0 for item in rows),
    }


@app.post("/confirm-review/<result_id>/<int:row_index>")
def confirm_review(result_id, row_index):
    _cleanup_expired()
    rows = _cached_rows(result_id)
    if rows is None or row_index < 0 or row_index >= len(rows):
        return {"error": "This result has expired."}, 404
    row = rows[row_index]
    if row["availability"] != "Specification Review":
        return {"error": "This item is not awaiting review."}, 400
    same_part_rows = [
        candidate for index, candidate in enumerate(rows)
        if index != row_index
        and candidate["part_number"] == row["part_number"]
        and candidate["availability"] == "Specification Review"
    ]
    row["alternatives"] = row.get("alternatives", []) + [
        {
            "description": candidate["description"],
            "vendor": candidate["vendor"],
            "unit_price": candidate["unit_price"],
            "total_price": candidate["unit_price"] * candidate["quantity"],
            "url": candidate["url"],
        }
        for candidate in same_part_rows
    ]
    rows[:] = [
        candidate for index, candidate in enumerate(rows)
        if index == row_index or candidate not in same_part_rows
    ]
    row["availability"] = "In Stock"
    row["confidence"] = "Reviewed"
    row["total_price"] = row["unit_price"] * row["quantity"]
    return {"row": row, "total": sum(item["total_price"] or 0 for item in rows)}


@app.get("/download/<result_id>")
def download(result_id):
    _cleanup_expired()
    rows = _cached_rows(result_id)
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
    except Exception:
        error_id = _error_id()
        logger.exception("Excel export failed (error %s)", error_id)
        return f"Could not create the Excel file (reference {error_id}).", 400


if __name__ == "__main__":
    import os

    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))

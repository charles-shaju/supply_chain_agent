from io import BytesIO

import openpyxl
import pytest
from werkzeug.datastructures import FileStorage

from app import app, rows_to_excel
from main import load_bom_items
from nodes.optimizer import calculate_optimal_purchases
from schemas import BOMItem, VendorQuote


def quote(part, price, *, pack=1, confidence="High"):
    return VendorQuote(
        vendor_name="Vendor",
        part_name=part,
        matched_title=part,
        unit_price=price,
        in_stock=True,
        shipping_cost=0,
        url="https://example.test/item",
        required_quantity=2,
        pack_size=pack,
        purchase_total=price,
        spec_confidence=confidence,
    )


def test_bom_parser_accepts_utf8_bom_and_rejects_invalid_quantity():
    valid = FileStorage(BytesIO(b"\xef\xbb\xbfPart,Qty\nR1,2\n"), filename="bom.csv")
    assert load_bom_items(valid)[0].quantity == 2
    invalid = FileStorage(BytesIO(b"Part,Qty\nR1,1.5\n"), filename="bom.csv")
    with pytest.raises(ValueError, match="whole number"):
        load_bom_items(invalid)


def test_optimizer_uses_purchase_total_for_pack_quote():
    plan = calculate_optimal_purchases(
        [quote("R1", 5, pack=2)],
        [BOMItem(part_name="R1", quantity=2, specs="")],
    )
    assert plan.selected_quotes[0].purchase_total == 5
    assert plan.total_item_cost == 5


def test_confirmation_and_alternative_routes_update_result():
    app.config.update(TESTING=True)
    client = app.test_client()
    from app import RESULTS_CACHE

    RESULTS_CACHE["result"] = [{
        "part_number": "R1", "description": "primary", "quantity": 1,
        "vendor": "A", "unit_price": 5, "total_price": 5,
        "availability": "In Stock", "confidence": "High", "url": "a",
        "alternatives": [{"description": "backup", "vendor": "B",
                          "unit_price": 6, "total_price": 6, "url": "b"}],
    }]
    response = client.post("/choose/result/0", json={"alternative_index": 0})
    assert response.status_code == 200
    assert response.get_json()["row"]["vendor"] == "B"
    RESULTS_CACHE["review"] = [{
        "part_number": "R1", "description": "review", "quantity": 1,
        "vendor": "A", "unit_price": 5, "total_price": None,
        "availability": "Specification Review", "confidence": "Low", "url": "a",
        "alternatives": [],
    }]
    response = client.post("/confirm-review/review/0")
    assert response.status_code == 200
    assert response.get_json()["row"]["availability"] == "In Stock"


def test_excel_export_contains_headers_and_totals():
    output = rows_to_excel([{
        "part_number": "R1", "description": "resistor", "quantity": 2,
        "vendor": "A", "unit_price": 3, "total_price": 6,
        "availability": "In Stock", "confidence": "High", "url": "https://example.test",
    }])
    sheet = openpyxl.load_workbook(output, read_only=True).active
    values = list(sheet.values)
    assert values[0][0] == "Part Number"
    assert values[-1][0] == "Component Cost Total (INR)"
    assert values[-1][1] == 6

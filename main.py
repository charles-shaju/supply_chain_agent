from dotenv import load_dotenv
load_dotenv()

import asyncio
import inspect
import os
import pandas as pd
from pathlib import Path
import re
import math
from typing import TypedDict, List, BinaryIO, Callable
from langgraph.graph import StateGraph, START, END
from schemas import BOMItem, VendorQuote, OptimizationPlan
from tools.scrapers import (
    BrowserSession,
    scrape_amazon,
    scrape_etstore,
    scrape_flyrobo,
    scrape_robocraze,
    scrape_robu,
    scrape_sunrom,
)
from nodes.normalizer import normalize_quotes, extract_price_float
from nodes.optimizer import calculate_optimal_purchases
from nodes.exporter import export_to_excel


def _is_candidate_relevant(title: str, requested_item: str) -> bool:
    """Exclude obvious search results for a different product or model."""
    tokenize = lambda value: re.findall(r"[a-z]+|\d+", value.lower())
    title_tokens = set(tokenize(title))
    requested_tokens = tokenize(requested_item)
    requested_text = " ".join(requested_tokens)
    requested_compact = re.sub(r"[^a-z0-9]", "", requested_item.lower())
    title_lower = title.lower()
    excluded_accessories = {
        "heatsink",
        "heatsinks",
        "heat",
        "sink",
        "bracket",
        "mount",
        "cable",
        "wire",
        "filter",
    }
    if "driver" in requested_text and title_tokens & excluded_accessories:
        return False
    if requested_compact == "esp32" and (
        title_tokens & {
        "breakout",
        "development",
        "board",
        "module",
        "adapter",
        }
        or any(
            phrase in title_lower
            for phrase in ("breakout", "development board", "devkit")
        )
    ):
        return False
    numeric_tokens = [token for token in requested_tokens if token.isdigit()]
    strict_numeric_tokens = [
        token
        for token in numeric_tokens
        if not re.search(
            rf"(?<![a-z]){re.escape(token)}(?![a-z])",
            requested_item.lower(),
        )
        or "nema" in requested_text
    ]
    if any(token not in title_tokens for token in strict_numeric_tokens):
        return False

    word_tokens = [token for token in requested_tokens if not token.isdigit()]
    if not word_tokens:
        return True
    if sum(token in title_tokens for token in word_tokens) < max(
        1, len(word_tokens) - 1
    ):
        return False

    required_properties = {
        "watertight": {"watertight", "waterproof", "sealed", "ip65", "ip66", "ip67", "ip68"},
        "waterproof": {"watertight", "waterproof", "sealed", "ip65", "ip66", "ip67", "ip68"},
    }
    for property_name, evidence_terms in required_properties.items():
        if property_name in requested_text and not (
            title_tokens & evidence_terms
        ):
            return False
    return True


def _pack_size(title: str) -> int:
    title_lower = title.lower()
    pack_matches = re.findall(
        r"(?:pack|set)\s+of\s+(\d+)", title_lower
    )
    if pack_matches:
        return max(1, int(pack_matches[-1]))
    piece_matches = re.findall(
        r"(\d+)\s*(?:pcs?|pieces?|units?)\b", title_lower
    )
    return max(1, int(piece_matches[-1])) if piece_matches else 1


class SourcingState(TypedDict):
    bom_items: List[BOMItem]
    quotes: List[VendorQuote]
    final_plan: OptimizationPlan
    destination_pin_code: str
    progress_callback: Callable[[int, int], None] | None

def load_bom_items(source: str | Path | BinaryIO) -> List[BOMItem]:
    filename = getattr(source, "filename", "") or getattr(source, "name", "")
    if isinstance(source, (str, Path)) and str(source).lower().endswith(
        (".xlsx", ".xls")
    ):
        df = pd.read_excel(source)
    elif filename.lower().endswith((".xlsx", ".xls")):
        df = pd.read_excel(source)
    else:
        df = pd.read_csv(source)

    aliases = {
        "partname": "part_name",
        "partnumber": "part_name",
        "partno": "part_name",
        "part": "part_name",
        "name": "part_name",
        "item": "part_name",
        "items": "part_name",
        "product": "part_name",
        "productname": "part_name",
        "component": "part_name",
        "componentname": "part_name",
        "componentpartnumber": "part_name",
        "sku": "part_name",
        "quantity": "quantity",
        "qty": "quantity",
        "q": "quantity",
        "requiredquantity": "quantity",
        "requiredqty": "quantity",
        "reqqty": "quantity",
        "count": "quantity",
        "nos": "quantity",
        "spec": "specs",
        "specification": "specs",
        "specifications": "specs",
        "description": "specs",
        "details": "specs",
        "itemdescription": "specs",
        "productdescription": "specs",
        "price": "input_price",
        "rate": "input_price",
        "amount": "input_amount",
    }

    def canonical_header(value: object) -> str:
        normalized = re.sub(r"[^a-z0-9]+", "", str(value).strip().lower())
        normalized = re.sub(r"\d+$", "", normalized)
        if normalized in aliases:
            return aliases[normalized]
        if any(token in normalized for token in ("quantity", "qty", "count", "numberof")):
            return "quantity"
        if any(
            token in normalized
            for token in ("part", "item", "product", "component", "sku", "name")
        ):
            return "part_name"
        if any(token in normalized for token in ("spec", "description", "detail")):
            return "specs"
        if any(token in normalized for token in ("price", "rate", "amount", "cost")):
            return "input_price"
        return normalized or "unnamed_column"

    def normalized_columns(frame: pd.DataFrame | list[object]) -> list[str]:
        columns = frame.columns if isinstance(frame, pd.DataFrame) else frame
        return [canonical_header(column) for column in columns]

    # Some workbooks include a title or blank row above the actual headers.
    # Detect a header row in the first few rows before applying aliases.
    if "quantity" not in normalized_columns(df):
        if hasattr(source, "seek"):
            source.seek(0)
        raw = pd.read_excel(source, header=None) if filename.lower().endswith(
            (".xlsx", ".xls")
        ) else pd.read_csv(source, header=None)
        for row_index in range(min(10, len(raw))):
            candidate = normalized_columns(raw.iloc[row_index].tolist())
            if "part_name" in candidate and "quantity" in candidate:
                df = raw.iloc[row_index + 1:].copy()
                df.columns = raw.iloc[row_index].tolist()
                break

    df = df.rename(columns={column: canonical_header(column) for column in df.columns})
    # Pandas may suffix repeated Excel headers (for example, Quantity.1).
    # Re-check the normalized names before validating required columns.
    df.columns = [
        canonical_header(column)
        for column in df.columns
    ]
    # If a file contains both `Name` and `Part Number`, they map to one field.
    # Combine duplicate aliases without rejecting the upload.
    for column in ("part_name", "quantity", "specs"):
        duplicate_columns = df.loc[:, df.columns == column]
        if duplicate_columns.shape[1] > 1:
            df[column] = duplicate_columns.bfill(axis=1).iloc[:, 0]
            df = df.loc[:, ~((df.columns == column) & (df.columns.duplicated(keep="first")))]
    # If a nonstandard quantity header survived, infer it from a numeric column.
    if "quantity" not in df.columns and "part_name" in df.columns:
        for column in df.columns:
            if column == "part_name":
                continue
            numeric_values = pd.to_numeric(df[column], errors="coerce")
            if numeric_values.notna().all():
                df = df.rename(columns={column: "quantity"})
                break
    required_columns = {"part_name", "quantity"}
    missing = required_columns - set(df.columns)
    if missing:
        raise ValueError(
            "BOM must contain a part/name/part_number column and a "
            f"quantity/qty column; missing {sorted(missing)}. "
            f"Detected columns: {list(df.columns)}"
        )

    df = df.dropna(how="all")
    items: List[BOMItem] = []
    for row_number, (_, row) in enumerate(df.iterrows(), start=2):
        part_value = row["part_name"]
        if pd.isna(part_value) or not str(part_value).strip():
            continue

        quantity_value = row["quantity"]
        if pd.isna(quantity_value) or not str(quantity_value).strip():
            raise ValueError(
                f"Missing quantity for {str(part_value).strip()!r} "
                f"on spreadsheet row {row_number}"
            )
        try:
            quantity_number = float(quantity_value)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"Quantity for {str(part_value).strip()!r} on spreadsheet row "
                f"{row_number} must be a positive whole number"
            ) from exc
        if not math.isfinite(quantity_number) or quantity_number <= 0:
            raise ValueError(
                f"Quantity for {str(part_value).strip()!r} on spreadsheet row "
                f"{row_number} must be a positive whole number"
            )
        if not quantity_number.is_integer():
            raise ValueError(
                f"Quantity for {str(part_value).strip()!r} on spreadsheet row "
                f"{row_number} must be a whole number"
            )

        items.append(
            BOMItem(
                part_name=str(part_value).strip(),
                quantity=int(quantity_number),
                specs=(
                    ""
                    if "specs" not in df.columns or pd.isna(row.get("specs"))
                    else str(row["specs"]).strip()
                ),
            )
        )
    if not items:
        raise ValueError("The BOM file does not contain any items")
    return items


def ingest_bom_node(_state: SourcingState):
    items = load_bom_items(Path(__file__).resolve().parent / "sample_bom.csv")
    pin_code = os.getenv("DESTINATION_PIN_CODE", "").strip()
    if not pin_code.isdigit() or len(pin_code) != 6:
        raise ValueError(
            "DESTINATION_PIN_CODE must be a valid six-digit destination PIN code"
        )
    return {"bom_items": items, "destination_pin_code": pin_code}

async def scrape_vendors_node(state: SourcingState):
    all_quotes: List[VendorQuote] = []
    search_cache: dict[str, list[dict]] = {}

    scraper_functions = [
        scrape_robu,
        scrape_robocraze,
        scrape_etstore,
        scrape_amazon,
        scrape_flyrobo,
        scrape_sunrom,
    ]
    total_items = len(state["bom_items"])
    async with BrowserSession() as browser_session:
        for item_index, item in enumerate(state["bom_items"], start=1):
            print(f"\n[Agent] Fetching live data for: {item.part_name}")

            cache_key = item.part_name.strip().casefold()
            if cache_key not in search_cache:
                vendor_results = []
                for scraper in scraper_functions:
                    try:
                        if "session" in inspect.signature(scraper).parameters:
                            result = await scraper(
                                item.part_name, session=browser_session
                            )
                        else:
                            # Keep compatibility with simple test/custom scrapers.
                            result = await scraper(item.part_name)
                        vendor_results.append(result)
                    except Exception as exc:
                        vendor_results.append(exc)
                search_cache[cache_key] = [
                    raw
                    for result in vendor_results
                    if isinstance(result, list)
                    for raw in result
                ]
                failed_vendors = [
                    type(result).__name__
                    for result in vendor_results
                    if isinstance(result, Exception)
                ]
                if failed_vendors:
                    print(
                        f"[Scraper] {len(failed_vendors)} vendor request(s) failed "
                        f"for {item.part_name}: {', '.join(failed_vendors)}"
                    )
            else:
                print(f"[Scraper] Reusing cached vendor results for: {item.part_name}")
            combined_raw = [
                raw
                for raw in search_cache[cache_key]
                if _is_candidate_relevant(raw["title"], item.part_name)
            ]

            # Normalize all candidates for this item in one Groq request.
            normalized = normalize_quotes(combined_raw, item.part_name, item.specs)
            for index, raw in enumerate(combined_raw):
                candidate_id = f"{raw['vendor']}-{index}"
                matched_title, confidence = normalized[candidate_id]
                definite_price = extract_price_float(raw["raw_price"])
                if definite_price <= 0:
                    continue
                pack_size = _pack_size(raw["title"])
                required_packs = math.ceil(item.quantity / pack_size)
                purchase_total = definite_price * required_packs
                quote = VendorQuote(
                    vendor_name=raw["vendor"],
                    part_name=item.part_name,
                    matched_title=matched_title,
                    unit_price=purchase_total / item.quantity,
                    in_stock=raw["in_stock"],
                    shipping_cost=0.0,
                    url=raw["url"],
                    required_quantity=item.quantity,
                    pack_size=pack_size,
                    purchase_total=purchase_total,
                    spec_confidence=confidence,
                )
                all_quotes.append(quote)
            callback = state.get("progress_callback")
            if callback:
                callback(item_index, total_items)

    return {"quotes": all_quotes}


async def source_bom(
    items: List[BOMItem],
    progress_callback: Callable[[int, int], None] | None = None,
) -> OptimizationPlan:
    scraped = await scrape_vendors_node(
        {
            "bom_items": items,
            "quotes": [],
            "final_plan": None,
            "destination_pin_code": "",
            "progress_callback": progress_callback,
        }
    )
    return calculate_optimal_purchases(scraped["quotes"], items)

def optimize_node(state: SourcingState):
    plan = calculate_optimal_purchases(state["quotes"], state["bom_items"])
    return {"final_plan": plan}

def export_node(state: SourcingState):
    export_to_excel(
        state["final_plan"],
        destination_pin_code=state["destination_pin_code"],
        output_file=str(Path(__file__).resolve().parent / "Sourcing_Report.xlsx"),
        oos_file=str(Path(__file__).resolve().parent / "OOS_Watchlist.xlsx"),
    )
    print("\n[Complete] Live sourcing report exported to Sourcing_Report.xlsx and OOS_Watchlist.xlsx")
    return {}

# Define Graph
builder = StateGraph(SourcingState)
builder.add_node("ingest_bom", ingest_bom_node)
builder.add_node("scrape_vendors", scrape_vendors_node)
builder.add_node("optimize", optimize_node)
builder.add_node("export", export_node)

builder.add_edge(START, "ingest_bom")
builder.add_edge("ingest_bom", "scrape_vendors")
builder.add_edge("scrape_vendors", "optimize")
builder.add_edge("optimize", "export")
builder.add_edge("export", END)

graph = builder.compile()

if __name__ == "__main__":
    asyncio.run(graph.ainvoke({}))
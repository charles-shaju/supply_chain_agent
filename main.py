from dotenv import load_dotenv
load_dotenv()

import asyncio
import os
import pandas as pd
from pathlib import Path
import re
from typing import TypedDict, List, BinaryIO
from langgraph.graph import StateGraph, START, END
from schemas import BOMItem, VendorQuote, OptimizationPlan
from tools.scrapers import (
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
    numeric_tokens = [token for token in requested_tokens if token.isdigit()]
    if any(token not in title_tokens for token in numeric_tokens):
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
    requested_text = " ".join(requested_tokens)
    for property_name, evidence_terms in required_properties.items():
        if property_name in requested_text and not (
            title_tokens & evidence_terms
        ):
            return False
    return True


class SourcingState(TypedDict):
    bom_items: List[BOMItem]
    quotes: List[VendorQuote]
    final_plan: OptimizationPlan
    destination_pin_code: str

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
    required_columns = {"part_name", "quantity"}
    missing = required_columns - set(df.columns)
    if missing:
        raise ValueError(
            "BOM must contain a part/name/part_number column and a "
            f"quantity/qty column; missing {sorted(missing)}. "
            f"Detected columns: {list(df.columns)}"
        )

    items = [
        BOMItem(
            part_name=row["part_name"],
            quantity=int(row["quantity"]),
            specs=(
                ""
                if "specs" not in df.columns or pd.isna(row.get("specs"))
                else str(row["specs"]).strip()
            ),
        )
        for _, row in df.iterrows()
    ]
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
    
    for item in state["bom_items"]:
        print(f"\n[Agent] Fetching live data for: {item.part_name}")
        
        scraper_tasks = [
            scrape_robu(item.part_name),
            scrape_robocraze(item.part_name),
            scrape_etstore(item.part_name),
            scrape_amazon(item.part_name),
            scrape_flyrobo(item.part_name),
            scrape_sunrom(item.part_name),
        ]

        raw_results = await asyncio.gather(*scraper_tasks)
        combined_raw = [
            raw
            for vendor_results in raw_results
            for raw in vendor_results
            if _is_candidate_relevant(raw["title"], item.part_name)
        ]
        
        # Normalize all candidates for this item in one Groq request.
        normalized = normalize_quotes(combined_raw, item.part_name, item.specs)
        for index, raw in enumerate(combined_raw):
            candidate_id = f"{raw['vendor']}-{index}"
            matched_title, confidence = normalized[candidate_id]
            definite_price = extract_price_float(raw["raw_price"])
            quote = VendorQuote(
                vendor_name=raw["vendor"],
                part_name=item.part_name,
                matched_title=matched_title,
                unit_price=definite_price,
                in_stock=raw["in_stock"],
                shipping_cost=0.0,
                url=raw["url"],
                required_quantity=item.quantity,
                spec_confidence=confidence,
            )
            # Retain scrapers' metadata
            all_quotes.append(quote)
            
    return {"quotes": all_quotes}


async def source_bom(items: List[BOMItem]) -> OptimizationPlan:
    scraped = await scrape_vendors_node(
        {
            "bom_items": items,
            "quotes": [],
            "final_plan": None,
            "destination_pin_code": "",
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
from dotenv import load_dotenv
load_dotenv()

import asyncio
import os
import pandas as pd
from pathlib import Path
import re
from typing import TypedDict, List
from langgraph.graph import StateGraph, START, END
from schemas import BOMItem, VendorQuote, OptimizationPlan
from tools.scrapers import scrape_robu, scrape_robocraze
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
    return sum(token in title_tokens for token in word_tokens) >= max(
        1, len(word_tokens) - 1
    )


class SourcingState(TypedDict):
    bom_items: List[BOMItem]
    quotes: List[VendorQuote]
    final_plan: OptimizationPlan
    destination_pin_code: str

def ingest_bom_node(_state: SourcingState):
    df = pd.read_csv(Path(__file__).resolve().parent / "sample_bom.csv")
    items = [
        BOMItem(
            part_name=row["part_name"],
            quantity=int(row["quantity"]),
            specs="" if pd.isna(row["specs"]) else str(row["specs"]).strip(),
        )
        for _, row in df.iterrows()
    ]
    if not items:
        raise ValueError("The BOM file does not contain any items")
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
        
        # Scrape Robu and Robocraze concurrently
        robu_task = scrape_robu(item.part_name)
        robocraze_task = scrape_robocraze(item.part_name)
        
        raw_results = await asyncio.gather(robu_task, robocraze_task)
        combined_raw = [
            raw
            for raw in raw_results[0] + raw_results[1]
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
            shipping_value = os.getenv(
                f"{raw['vendor'].upper()}_SHIPPING_COST",
                "50.0" if raw["vendor"] == "robu" else "80.0",
            )
            try:
                quote.shipping_cost = float(shipping_value)
            except ValueError as exc:
                raise ValueError(
                    f"Invalid shipping estimate for {raw['vendor']}: {shipping_value!r}"
                ) from exc
            if quote.shipping_cost < 0:
                raise ValueError(
                    f"Shipping estimate for {raw['vendor']} cannot be negative"
                )
            quote.required_quantity = item.quantity
            
            all_quotes.append(quote)
            
    return {"quotes": all_quotes}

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
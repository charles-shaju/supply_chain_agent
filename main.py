from dotenv import load_dotenv
load_dotenv()

import asyncio
import pandas as pd
from typing import TypedDict, List
from langgraph.graph import StateGraph, START, END
from schemas import BOMItem, VendorQuote, OptimizationPlan
from tools.scrapers import scrape_robu, scrape_robocraze
from nodes.normalizer import normalize_quote
from nodes.optimizer import calculate_optimal_purchases
from nodes.exporter import export_to_excel

class SourcingState(TypedDict):
    bom_items: List[BOMItem]
    quotes: List[VendorQuote]
    final_plan: OptimizationPlan

def ingest_bom_node(state: SourcingState):
    df = pd.read_csv("sample_bom.csv")
    items = [BOMItem(part_name=row["part_name"], quantity=row["quantity"], specs=row["specs"]) for _, row in df.iterrows()]
    return {"bom_items": items}

async def scrape_vendors_node(state: SourcingState):
    all_quotes: List[VendorQuote] = []
    
    for item in state["bom_items"]:
        print(f"\n[Agent] Fetching live data for: {item.part_name}")
        
        # Scrape Robu and Robocraze concurrently
        robu_task = scrape_robu(item.part_name)
        robocraze_task = scrape_robocraze(item.part_name)
        
        raw_results = await asyncio.gather(robu_task, robocraze_task)
        combined_raw = raw_results[0] + raw_results[1]
        
        # Normalize raw scraped items into structured VendorQuote objects via OpenAI
        for raw in combined_raw:
            quote = normalize_quote(
                raw_html=f"Title: {raw['title']}, Price: {raw['raw_price']}", 
                target_item=item.part_name, 
                target_specs=item.specs,
                raw_price_input=raw['raw_price']
            )
            # Retain scrapers' metadata
            quote.vendor_name = raw["vendor"]
            quote.url = raw["url"]
            quote.in_stock = raw["in_stock"]
            quote.shipping_cost = 50.0 if raw["vendor"] == "robu" else 80.0
            
            all_quotes.append(quote)
            
    return {"quotes": all_quotes}

def optimize_node(state: SourcingState):
    plan = calculate_optimal_purchases(state["quotes"], state["bom_items"])
    return {"final_plan": plan}

def export_node(state: SourcingState):
    export_to_excel(state["final_plan"])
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
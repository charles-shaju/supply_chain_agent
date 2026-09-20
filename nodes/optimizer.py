from schemas import VendorQuote, OptimizationPlan, BOMItem
from collections import defaultdict

def _quote_total(quote: VendorQuote) -> float:
    return quote.purchase_total or quote.unit_price * quote.required_quantity


def calculate_optimal_purchases(quotes: list[VendorQuote], bom_items: list[BOMItem]) -> OptimizationPlan:
    # Separate in-stock quotes from out-of-stock items
    available_quotes = [
        q for q in quotes
        if q.in_stock and q.spec_confidence == "High"
    ]
    review_quotes = [
        q for q in quotes
        if q.in_stock and q.spec_confidence != "High"
    ]
    review_quotes.sort(key=_quote_total)
    review_by_part = defaultdict(list)
    for quote in review_quotes:
        review_by_part[quote.part_name].append(quote)
    review_quotes = [
        quote
        for part_quotes in review_by_part.values()
        for quote in part_quotes[:5]
    ]
    
    # Group quotes by part name to select the cheapest vendor per part
    part_groups = defaultdict(list)
    for q in available_quotes:
        part_groups[q.part_name].append(q)
    review_groups = defaultdict(list)
    for q in review_quotes:
        review_groups[q.part_name].append(q)

    selected = []
    alternatives = {}
    for group in part_groups.values():
        group.sort(key=_quote_total)
        best_quote = group[0]
        selected.append(best_quote)
        alternatives[best_quote.part_name] = (group[1:3] + review_groups[best_quote.part_name])[:2]

    item_total = sum(_quote_total(q) for q in selected)
    shipping_total = 0.0
    
    # Identify items with no in-stock quotes
    fulfilled_parts = {q.part_name for q in selected}
    fulfilled_parts.update(q.part_name for q in review_quotes)
    oos_items = [b for b in bom_items if b.part_name not in fulfilled_parts]

    return OptimizationPlan(
        selected_quotes=selected,
        alternatives=alternatives,
        review_quotes=review_quotes,
        out_of_stock_items=oos_items,
        total_item_cost=item_total,
        total_shipping_cost=shipping_total,
        grand_total=item_total
    )
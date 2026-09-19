from schemas import VendorQuote, OptimizationPlan, BOMItem
from collections import defaultdict

def calculate_optimal_purchases(quotes: list[VendorQuote], bom_items: list[BOMItem]) -> OptimizationPlan:
    # Separate in-stock quotes from out-of-stock items
    available_quotes = [q for q in quotes if q.in_stock]
    
    # Group quotes by part name to select the cheapest vendor per part
    part_groups = defaultdict(list)
    for q in available_quotes:
        part_groups[q.part_name].append(q)

    selected = []
    vendor_shipping_charges = set()

    for group in part_groups.values():
        # Sort by unit price + estimated shipping
        group.sort(key=lambda x: x.unit_price * x.required_quantity + x.shipping_cost)
        best_quote = group[0]
        selected.append(best_quote)
        vendor_shipping_charges.add((best_quote.vendor_name, best_quote.shipping_cost))

    item_total = sum(q.unit_price * q.required_quantity for q in selected)
    shipping_total = sum(cost for _, cost in vendor_shipping_charges)
    
    # Identify items with no in-stock quotes
    fulfilled_parts = {q.part_name for q in selected}
    oos_items = [b for b in bom_items if b.part_name not in fulfilled_parts]

    return OptimizationPlan(
        selected_quotes=selected,
        out_of_stock_items=oos_items,
        total_item_cost=item_total,
        total_shipping_cost=shipping_total,
        grand_total=item_total + shipping_total
    )
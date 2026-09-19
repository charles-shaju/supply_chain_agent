import re

from langchain_ollama import ChatOllama

from schemas import VendorQuote


llm = ChatOllama(model="llama3.2", temperature=0)
structured_llm = llm.with_structured_output(VendorQuote)


def extract_price_float(raw_price_str: str) -> float:
    """Extracts the first valid numerical sequence from messy Shopify HTML blocks."""
    if not raw_price_str:
        return 0.0

    cleaned = re.sub(r'[^\d.]', ' ', str(raw_price_str))
    numbers = [float(n) for n in cleaned.split() if n.replace('.', '', 1).isdigit()]

    valid_prices = [n for n in numbers if 20 <= n <= 100000]
    return valid_prices[0] if valid_prices else 0.0


def normalize_quote(
    raw_html: str,
    target_item: str,
    target_specs: str,
    raw_price_input: str = "",
) -> VendorQuote:
    """Normalize scraped product data into a structured vendor quote."""
    definite_price = extract_price_float(raw_price_input)

    prompt = f"""
    Analyze the scraped product data for the requested item.
    Requested Item: {target_item}
    Requested Specifications: {target_specs}
    Scraped Product Details: {raw_html}

    Task:
    1. Extract a clean product title matching the item.
    2. Determine if in_stock is true or false.
    3. Set spec_confidence to 'High' or 'Low'.
    """

    try:
        quote = structured_llm.invoke(prompt)
        quote.unit_price = definite_price
        quote.in_stock = definite_price > 0
        return quote
    except Exception as e:
        print(f"[Normalizer Fallback] Using deterministic values: {e}")
        return VendorQuote(
            vendor_name="",
            part_name=target_item,
            matched_title=target_item,
            unit_price=definite_price,
            in_stock=definite_price > 0,
            shipping_cost=0.0,
            url="",
            spec_confidence="High" if definite_price > 0 else "Low"
        )

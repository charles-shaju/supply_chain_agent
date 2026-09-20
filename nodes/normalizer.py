import os
import re

from dotenv import load_dotenv
from langchain_groq import ChatGroq

from schemas import NormalizationBatch


load_dotenv()

llm = ChatGroq(
    model=os.getenv("GROQ_MODEL", "openai/gpt-oss-120b"),
    temperature=0,
)
batch_structured_llm = llm.with_structured_output(
    NormalizationBatch,
    method="json_mode",
)


def extract_price_float(raw_price_str: str) -> float:
    """Extracts the first valid numerical sequence from messy Shopify HTML blocks."""
    if not raw_price_str:
        return 0.0

    matches = re.findall(r"\d[\d,]*(?:\.\d+)?", str(raw_price_str))
    numbers = [float(value.replace(",", "")) for value in matches]

    valid_prices = [n for n in numbers if 0 < n <= 100000]
    return valid_prices[0] if valid_prices else 0.0


def normalize_quotes(
    raw_products: list[dict],
    target_item: str,
    target_specs: str,
) -> dict[str, tuple[str, str]]:
    """Normalize all candidates for one BOM item in a single Groq request."""
    if not raw_products:
        return {}

    candidates = [
        {
            "candidate_id": f"{product['vendor']}-{index}",
            "title": product["title"],
            "price": product["raw_price"],
        }
        for index, product in enumerate(raw_products)
    ]
    prompt = f"""
    Compare these product candidates with the requested item and specifications.
    Requested Item: {target_item}
    Requested Specifications: {target_specs or "None; do not apply extra restrictions"}
    Candidates: {candidates}

    Return one result for every candidate. Preserve each candidate_id exactly.
    Set matched_title to the candidate's clean product title.
    Set spec_confidence to High when the title matches the requested item.
    Do not mark an accessory, heatsink, bracket, cable, breakout board,
    development board, or adapter as High when the requested item is the
    underlying component.
    A product sold as a multi-piece pack is still a match, but preserve its
    pack wording in matched_title.
    If no extra specifications were provided, do not invent or require any.
    If extra specifications were provided, use them as matching requirements.
    Return only valid JSON in this shape:
    {{"results": [
      {{"candidate_id": "vendor-0", "matched_title": "...",
        "spec_confidence": "High"}}
    ]}}
    Never use null values.
    """

    try:
        batch = batch_structured_llm.invoke(prompt)
        results = {
            result.candidate_id: (
                result.matched_title,
                "High" if result.spec_confidence == "High" else "Low",
            )
            for result in batch.results
        }
        expected_ids = {candidate["candidate_id"] for candidate in candidates}
        if set(results) != expected_ids:
            raise ValueError(
                f"Normalization response IDs did not match candidates: "
                f"expected {expected_ids}, received {set(results)}"
            )
        return results
    except Exception as exc:
        print(f"[Normalizer Fallback] Batch failed for {target_item}: {exc}")
        return {
            candidate["candidate_id"]: (
                candidate["title"],
                "Low",
            )
            for candidate in candidates
        }

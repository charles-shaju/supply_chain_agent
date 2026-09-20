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


def _tokens(value: str) -> set[str]:
    return set(re.findall(r"[a-z]+|\d+(?:\.\d+)?", value.lower()))


def _deterministic_confidence(
    title: str,
    target_item: str,
    target_specs: str,
) -> str:
    """Keep obvious matches usable when the normalizer service is unavailable."""
    title_tokens = _tokens(title)
    requested_tokens = _tokens(f"{target_item} {target_specs}")
    item_tokens = _tokens(target_item)
    excluded = {
        "accessory", "adapter", "board", "breakout", "bracket", "cable",
        "devkit", "development", "heatsink", "module", "mount", "wire",
    }
    if title_tokens & excluded and not (title_tokens & item_tokens) >= {"board"}:
        return "Low"
    required_numbers = {token for token in requested_tokens if token[0].isdigit()}
    if not required_numbers.issubset(title_tokens):
        return "Low"
    meaningful_item_tokens = {
        token for token in item_tokens if len(token) > 1 and not token.isdigit()
    }
    if meaningful_item_tokens and (
        len(meaningful_item_tokens & title_tokens)
        < max(1, len(meaningful_item_tokens) - 1)
    ):
        return "Low"
    return "High"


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
        results = {}
        for result in batch.results:
            confidence = (
                "High"
                if str(result.spec_confidence).strip().lower() == "high"
                else "Low"
            )
            results[result.candidate_id] = (result.matched_title, confidence)
        expected_ids = {candidate["candidate_id"] for candidate in candidates}
        if set(results) != expected_ids:
            missing_ids = expected_ids - set(results)
            by_id = {candidate["candidate_id"]: candidate for candidate in candidates}
            for candidate_id in missing_ids:
                candidate = by_id[candidate_id]
                results[candidate_id] = (
                    candidate["title"],
                    _deterministic_confidence(
                        candidate["title"], target_item, target_specs
                    ),
                )
        return results
    except Exception as exc:
        print(f"[Normalizer Fallback] Batch failed for {target_item}: {exc}")
        return {
            candidate["candidate_id"]: (
                candidate["title"],
                _deterministic_confidence(
                    candidate["title"], target_item, target_specs
                ),
            )
            for candidate in candidates
        }

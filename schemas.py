from typing import List, Literal

from pydantic import BaseModel, Field

class BOMItem(BaseModel):
    part_name: str = Field(description="Name of the component from the BOM")
    quantity: int = Field(gt=0, description="Required quantity")
    specs: str = Field(description="Key specifications or technical requirements")

class VendorQuote(BaseModel):
    vendor_name: str
    part_name: str
    matched_title: str
    unit_price: float = Field(ge=0)
    in_stock: bool
    shipping_cost: float = Field(ge=0)
    url: str
    required_quantity: int = 1
    pack_size: int = Field(default=1, gt=0)
    purchase_total: float = Field(default=0, ge=0)
    spec_confidence: Literal["High", "Low"] = Field(
        description="'High' or 'Low' depending on spec alignment"
    )


class NormalizedCandidate(BaseModel):
    candidate_id: str
    matched_title: str
    spec_confidence: str


class NormalizationBatch(BaseModel):
    results: List[NormalizedCandidate]


class OptimizationPlan(BaseModel):
    selected_quotes: List[VendorQuote]
    alternatives: dict[str, List[VendorQuote]] = Field(default_factory=dict)
    review_quotes: List[VendorQuote] = Field(default_factory=list)
    out_of_stock_items: List[BOMItem]
    total_item_cost: float
    total_shipping_cost: float
    grand_total: float
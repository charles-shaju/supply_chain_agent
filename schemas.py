from pydantic import BaseModel, Field
from typing import List, Optional

class BOMItem(BaseModel):
    part_name: str = Field(description="Name of the component from the BOM")
    quantity: int = Field(description="Required quantity")
    specs: str = Field(description="Key specifications or technical requirements")

class VendorQuote(BaseModel):
    vendor_name: str
    part_name: str
    matched_title: str
    unit_price: float
    in_stock: bool
    shipping_cost: float
    url: str
    spec_confidence: str = Field(description="'High' or 'Low' depending on spec alignment")

class OptimizationPlan(BaseModel):
    selected_quotes: List[VendorQuote]
    out_of_stock_items: List[BOMItem]
    total_item_cost: float
    total_shipping_cost: float
    grand_total: float
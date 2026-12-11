"""The structured shape every invoice is extracted into."""
from typing import Optional

from pydantic import BaseModel, Field


class LineItem(BaseModel):
    description: str = Field(description="What was bought, as written on the invoice")
    quantity: float = Field(default=1, description="Quantity; 1 if not stated")
    unit_price: float = Field(default=0, description="Price per unit, without tax")
    amount: float = Field(description="Line total, without tax")
    category: Optional[str] = Field(default=None, description="Bookkeeping category chosen from the provided list")


class Invoice(BaseModel):
    vendor_name: str = Field(description="The supplier who issued the invoice")
    invoice_number: str = Field(description="Invoice number or ID, exactly as printed")
    invoice_date: Optional[str] = Field(default=None, description="Issue date as YYYY-MM-DD")
    due_date: Optional[str] = Field(default=None, description="Payment due date as YYYY-MM-DD")
    po_number: Optional[str] = Field(default=None, description="Purchase order number, if any")
    currency: str = Field(default="USD", description="ISO currency code")
    line_items: list[LineItem] = Field(default_factory=list)
    subtotal: float = Field(default=0, description="Sum before tax")
    tax: float = Field(default=0, description="Total tax; 0 if none")
    total: float = Field(description="Amount due, including tax")


class Issue(BaseModel):
    code: str
    message: str

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Optional


@dataclass(frozen=True, slots=True)
class NoteItemInputDTO:
    """Ítem de entrada para Nota Crédito o Nota Débito."""

    quantity: Decimal = Decimal("1.00")
    unit_price: Decimal = Decimal("0.00")
    product_id: Optional[int] = None
    description: str = ""
    discount: Decimal = Decimal("0.00")
    tax: Decimal = Decimal("0.00")


@dataclass(frozen=True, slots=True)
class CreditNoteCreateDTO:
    """DTO para emitir una Nota Crédito vinculada a una factura de origen."""

    origin_invoice_id: int
    reason: str
    note_concept: str = "VALUE_DISCOUNT"
    affects_inventory: bool = False
    refund: bool = False
    refund_method: Optional[str] = None
    cash_session_id: Optional[int] = None
    financial_account_id: Optional[int] = None
    issue_date: Optional[date] = None
    notes: Optional[str] = None
    template_id: Optional[int] = None
    items: list[NoteItemInputDTO] = field(default_factory=list)
    company_id: Optional[int] = None


@dataclass(frozen=True, slots=True)
class DebitNoteCreateDTO:
    """DTO para emitir una Nota Débito vinculada a una factura de origen."""

    origin_invoice_id: int
    reason: str
    note_concept: str = "DEBIT_CHARGE"
    issue_date: Optional[date] = None
    notes: Optional[str] = None
    template_id: Optional[int] = None
    items: list[NoteItemInputDTO] = field(default_factory=list)
    company_id: Optional[int] = None

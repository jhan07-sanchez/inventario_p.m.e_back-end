from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.invoices.dto.note_dto import DebitNoteCreateDTO
from apps.invoices.models import Invoice
from apps.invoices.services.adjustment_note_helper import (
    build_company_snapshot,
    compute_and_persist_note_items,
    generate_note_number,
    invalidate_financial_caches_for_origin,
    lock_and_validate_origin_invoice,
    record_note_audit,
    resolve_note_template,
)


class DebitNoteService:
    """
    Servicio transaccional para emisión de Notas Débito (DEBIT_NOTE) internas
    vinculadas a una factura o documento emitido.

    Incrementa formalmente el valor de la obligación (CxC para ventas o CxP para compras)
    conservando inmutable el documento de origen y garantizando trazabilidad completa.
    """

    @staticmethod
    def _validate_reason(reason: str | None) -> str:
        clean = (reason or "").strip()
        if len(clean) < 5:
            raise ValidationError(
                "Debe indicar un motivo obligatorio de al menos 5 caracteres para emitir una Nota Débito."
            )
        return clean[:255]

    @classmethod
    @transaction.atomic
    def create_and_issue(
        cls,
        dto: DebitNoteCreateDTO,
        user=None,
    ) -> dict:
        reason = cls._validate_reason(dto.reason)
        if dto.note_concept not in Invoice.NoteConcept.values:
            raise ValidationError("El concepto de la Nota Débito no es válido.")

        origin_invoice, sale, purchase = lock_and_validate_origin_invoice(
            origin_invoice_id=dto.origin_invoice_id,
            company_id=dto.company_id,
        )
        company_id = origin_invoice.company_id

        template = resolve_note_template(
            document_type=Invoice.DocumentType.DEBIT_NOTE,
            company_id=company_id,
            template_id=dto.template_id,
        )
        doc_number = generate_note_number(
            company_id=company_id,
            document_type=Invoice.DocumentType.DEBIT_NOTE,
        )
        snapshot = build_company_snapshot(company_id)

        note_invoice = Invoice.objects.create(
            company_id=company_id,
            invoice_number=doc_number,
            document_type=Invoice.DocumentType.DEBIT_NOTE,
            status=Invoice.Status.ISSUED,
            issue_date=dto.issue_date or timezone.localdate(),
            template=template,
            purchase=purchase,
            sale=sale,
            origin_invoice=origin_invoice,
            adjustment_reason=reason,
            note_concept=dto.note_concept,
            affects_inventory=False,
            created_by=user if getattr(user, "is_authenticated", False) else None,
            notes=(dto.notes or "").strip() or reason,
            **snapshot,
        )

        _, _, _, total_sum, _ = compute_and_persist_note_items(
            note_invoice=note_invoice,
            items_dto=dto.items,
            company_id=company_id,
        )

        record_note_audit(
            event="DEBIT_NOTE_ISSUED",
            note_invoice=note_invoice,
            origin_invoice=origin_invoice,
            user=user,
        )
        invalidate_financial_caches_for_origin(
            company_id=company_id,
            has_sale=(sale is not None),
            has_purchase=(purchase is not None),
            affects_inventory=False,
        )

        return {
            "debit_note": note_invoice,
            "total": str(total_sum),
        }

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from django.db.models import Sum

from apps.invoices.models import Invoice, InvoiceItem


class InvoiceAdjustmentSelector:
    """
    Selector centralizado para calcular el impacto acumulado de Notas Crédito
    y Notas Débito emitidas sobre ventas, compras y facturas de origen.

    Garantiza coherencia financiera única entre Facturación, Cartera (CxC),
    Cuentas por Pagar (CxP), Abonos y Devoluciones Parciales.
    """

    NOTE_DOCUMENT_TYPES = (
        Invoice.DocumentType.CREDIT_NOTE,
        Invoice.DocumentType.DEBIT_NOTE,
    )

    @classmethod
    def get_sale_adjustment_map(cls, sale_ids: list[int]) -> dict[int, dict[str, Decimal]]:
        """
        Retorna por sale_id:
        {credit_notes_total, debit_notes_total, refunded_notes_total}
        calculado en una única consulta agregada SQL.
        """
        result: dict[int, dict[str, Decimal]] = {
            sid: {
                "credit_notes_total": Decimal("0.00"),
                "debit_notes_total": Decimal("0.00"),
                "refunded_notes_total": Decimal("0.00"),
            }
            for sid in sale_ids
        }
        if not sale_ids:
            return result

        rows = (
            Invoice.objects.filter(
                sale_id__in=sale_ids,
                document_type__in=cls.NOTE_DOCUMENT_TYPES,
                status=Invoice.Status.ISSUED,
                is_active=True,
            )
            .values("sale_id", "document_type")
            .annotate(
                sum_total=Sum("total"),
                sum_refunded=Sum("refunded_amount"),
            )
        )
        for row in rows:
            sid = row["sale_id"]
            if sid not in result:
                continue
            amt = row["sum_total"] or Decimal("0.00")
            ref = row["sum_refunded"] or Decimal("0.00")
            if row["document_type"] == Invoice.DocumentType.CREDIT_NOTE:
                result[sid]["credit_notes_total"] += amt
                result[sid]["refunded_notes_total"] += ref
            elif row["document_type"] == Invoice.DocumentType.DEBIT_NOTE:
                result[sid]["debit_notes_total"] += amt

        return result

    @classmethod
    def get_purchase_adjustment_map(
        cls, purchase_ids: list[int]
    ) -> dict[int, dict[str, Decimal]]:
        """
        Retorna por purchase_id:
        {credit_notes_total, debit_notes_total, refunded_notes_total}
        calculado en una única consulta agregada SQL.
        """
        result: dict[int, dict[str, Decimal]] = {
            pid: {
                "credit_notes_total": Decimal("0.00"),
                "debit_notes_total": Decimal("0.00"),
                "refunded_notes_total": Decimal("0.00"),
            }
            for pid in purchase_ids
        }
        if not purchase_ids:
            return result

        rows = (
            Invoice.objects.filter(
                purchase_id__in=purchase_ids,
                document_type__in=cls.NOTE_DOCUMENT_TYPES,
                status=Invoice.Status.ISSUED,
                is_active=True,
            )
            .values("purchase_id", "document_type")
            .annotate(
                sum_total=Sum("total"),
                sum_refunded=Sum("refunded_amount"),
            )
        )
        for row in rows:
            pid = row["purchase_id"]
            if pid not in result:
                continue
            amt = row["sum_total"] or Decimal("0.00")
            ref = row["sum_refunded"] or Decimal("0.00")
            if row["document_type"] == Invoice.DocumentType.CREDIT_NOTE:
                result[pid]["credit_notes_total"] += amt
                result[pid]["refunded_notes_total"] += ref
            elif row["document_type"] == Invoice.DocumentType.DEBIT_NOTE:
                result[pid]["debit_notes_total"] += amt

        return result

    @classmethod
    def get_single_sale_adjustments(cls, sale_id: int) -> dict[str, Decimal]:
        return cls.get_sale_adjustment_map([sale_id])[sale_id]

    @classmethod
    def get_single_purchase_adjustments(cls, purchase_id: int) -> dict[str, Decimal]:
        return cls.get_purchase_adjustment_map([purchase_id])[purchase_id]

    @classmethod
    def get_origin_invoice_returned_quantities(
        cls, origin_invoice_id: int
    ) -> dict[int, Decimal]:
        """
        Suma cantidades previamente acreditadas/devueltas por product_id sobre
        una factura de origen usando únicamente Notas Crédito vigentes (no anuladas).
        """
        rows = (
            InvoiceItem.objects.filter(
                invoice__origin_invoice_id=origin_invoice_id,
                invoice__document_type=Invoice.DocumentType.CREDIT_NOTE,
                invoice__is_active=True,
                deleted_at__isnull=True,
                product_id__isnull=False,
            )
            .exclude(invoice__status=Invoice.Status.CANCELLED)
            .values("product_id")
            .annotate(returned_qty=Sum("quantity"))
        )
        return {
            row["product_id"]: (row["returned_qty"] or Decimal("0.00"))
            for row in rows
            if row["product_id"] is not None
        }

    @classmethod
    def get_origin_invoice_note_totals(cls, origin_invoice_id: int) -> dict[str, Decimal]:
        """
        Retorna el acumulado de Notas Crédito y Notas Débito asociadas a una factura de origen.
        """
        rows = (
            Invoice.objects.filter(
                origin_invoice_id=origin_invoice_id,
                document_type__in=cls.NOTE_DOCUMENT_TYPES,
                is_active=True,
            )
            .exclude(status=Invoice.Status.CANCELLED)
            .values("document_type")
            .annotate(
                sum_total=Sum("total"),
                sum_refunded=Sum("refunded_amount"),
            )
        )
        nc_total = Decimal("0.00")
        nd_total = Decimal("0.00")
        refunded_total = Decimal("0.00")
        for row in rows:
            amt = row["sum_total"] or Decimal("0.00")
            ref = row["sum_refunded"] or Decimal("0.00")
            if row["document_type"] == Invoice.DocumentType.CREDIT_NOTE:
                nc_total += amt
                refunded_total += ref
            elif row["document_type"] == Invoice.DocumentType.DEBIT_NOTE:
                nd_total += amt

        return {
            "credit_notes_total": nc_total,
            "debit_notes_total": nd_total,
            "refunded_notes_total": refunded_total,
        }

    @classmethod
    def get_invoice_adjustment_summary(cls, origin_invoice: Invoice) -> dict:
        """
        Construye el resumen completo de ajustes y cantidades disponibles para
        devolución de una factura de origen.
        """
        returned_map = cls.get_origin_invoice_returned_quantities(origin_invoice.pk)
        totals = cls.get_origin_invoice_note_totals(origin_invoice.pk)
        orig_total = origin_invoice.total or Decimal("0.00")
        nc_total = totals["credit_notes_total"]
        nd_total = totals["debit_notes_total"]
        effective_total = max(Decimal("0.00"), orig_total - nc_total + nd_total)
        available_credit = max(Decimal("0.00"), orig_total - nc_total)

        sold_qty_by_product: dict[int, dict] = defaultdict(
            lambda: {
                "product_id": None,
                "product_name": "",
                "product_code": "",
                "original_quantity": Decimal("0.00"),
                "unit_price": Decimal("0.00"),
                "discount": Decimal("0.00"),
                "tax": Decimal("0.00"),
                "subtotal": Decimal("0.00"),
            }
        )
        for item in origin_invoice.items.select_related("product").filter(
            deleted_at__isnull=True
        ):
            if item.product_id is None:
                continue
            entry = sold_qty_by_product[item.product_id]
            entry["product_id"] = item.product_id
            entry["product_name"] = item.product.name if item.product else ""
            entry["product_code"] = item.product.code if item.product else ""
            entry["original_quantity"] += item.quantity or Decimal("0.00")
            entry["unit_price"] = item.unit_price or Decimal("0.00")
            entry["discount"] += item.discount or Decimal("0.00")
            entry["tax"] += item.tax or Decimal("0.00")
            entry["subtotal"] += item.subtotal or Decimal("0.00")

        returnable_items = []
        for pid, entry in sold_qty_by_product.items():
            returned_qty = returned_map.get(pid, Decimal("0.00"))
            available_qty = max(
                Decimal("0.00"), entry["original_quantity"] - returned_qty
            )
            returnable_items.append(
                {
                    "product_id": pid,
                    "product_name": entry["product_name"],
                    "product_code": entry["product_code"],
                    "original_quantity": str(entry["original_quantity"]),
                    "returned_quantity": str(returned_qty),
                    "available_quantity": str(available_qty),
                    "unit_price": str(entry["unit_price"]),
                    "line_discount": str(entry["discount"]),
                    "line_tax": str(entry["tax"]),
                }
            )

        notes = list(
            Invoice.objects.filter(
                origin_invoice_id=origin_invoice.pk,
                document_type__in=cls.NOTE_DOCUMENT_TYPES,
                is_active=True,
            )
            .order_by("-created_at", "-id")
            .values(
                "id",
                "invoice_number",
                "document_type",
                "status",
                "note_concept",
                "adjustment_reason",
                "affects_inventory",
                "subtotal",
                "discount",
                "tax",
                "total",
                "refunded_amount",
                "issue_date",
                "created_at",
            )
        )
        for note in notes:
            for k in ("subtotal", "discount", "tax", "total", "refunded_amount"):
                note[k] = str(note[k]) if note[k] is not None else "0.00"
            if note["issue_date"]:
                note["issue_date"] = str(note["issue_date"])
            if note["created_at"]:
                note["created_at"] = note["created_at"].isoformat()

        return {
            "origin_invoice_id": origin_invoice.pk,
            "origin_invoice_number": origin_invoice.invoice_number,
            "origin_document_type": origin_invoice.document_type,
            "origin_status": origin_invoice.status,
            "sale_id": origin_invoice.sale_id,
            "purchase_id": origin_invoice.purchase_id,
            "original_total": str(orig_total),
            "credit_notes_total": str(nc_total),
            "debit_notes_total": str(nd_total),
            "effective_total": str(effective_total),
            "available_credit_amount": str(available_credit),
            "refunded_notes_total": str(totals["refunded_notes_total"]),
            "fiscal_compliance_notice": (
                "Documento interno comercial/financiero. NO constituye validación electrónica DIAN "
                "(sin firma digital XML UBL 2.1 ni CUDE transmitido)."
            ),
            "returnable_items": returnable_items,
            "notes": notes,
        }

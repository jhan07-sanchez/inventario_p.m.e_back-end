from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from django.utils import timezone


@dataclass(frozen=True, slots=True)
class AgingDocumentItem:
    """
    Contrato tipado de entrada para el cálculo uniforme de envejecimiento financiero
    tanto para Cuentas por Cobrar (Cartera) como Cuentas por Pagar (CxP).
    """

    document_id: int
    document_number: str
    partner_id: int | None
    partner_name: str
    issue_date: date
    due_date: date | None
    pending_amount: Decimal


class FinancialAgingSelector:
    """
    Motor unificado de Aging (envejecimiento financiero) para Cartera y CxP.

    Reglas financieras:
    - Basado en fechas de vencimiento reales (`due_date`).
    - NO asume automáticamente un plazo arbitrario de 30 días cuando falta `due_date`.
    - Los documentos sin `due_date` NO se marcan como vencidos; se contabilizan
      en `without_due_date` y se clasifican por antigüedad desde `issue_date`
      con advertencia explícita para auditoría y control interno.
    """

    BUCKET_DEFINITIONS = (
        ("0_30", "0–30 días"),
        ("31_60", "31–60 días"),
        ("61_90", "61–90 días"),
        ("over_90", "Más de 90 días"),
    )

    @classmethod
    def _resolve_bucket_key(cls, days: int) -> str:
        if days <= 30:
            return "0_30"
        if days <= 60:
            return "31_60"
        if days <= 90:
            return "61_90"
        return "over_90"

    @classmethod
    def compute_aging(
        cls,
        items: list[AgingDocumentItem],
        *,
        cutoff_date: date | None = None,
        partner_label: str = "Tercero",
    ) -> dict:
        effective_cutoff = cutoff_date or timezone.localdate()

        buckets = {
            code: {
                "bucket": code,
                "label": label,
                "count": 0,
                "amount": Decimal("0.00"),
                "overdue_count": 0,
                "overdue_amount": Decimal("0.00"),
            }
            for code, label in cls.BUCKET_DEFINITIONS
        }

        total_pending = Decimal("0.00")
        total_overdue = Decimal("0.00")
        total_count = 0
        overdue_count = 0
        current_not_due_count = 0
        current_not_due_amount = Decimal("0.00")
        without_due_date_count = 0
        without_due_date_amount = Decimal("0.00")

        partner_totals: dict[str, dict] = defaultdict(
            lambda: {
                "partner_id": None,
                "partner_name": partner_label,
                "count": 0,
                "total_pending": Decimal("0.00"),
                "total_overdue": Decimal("0.00"),
                "0_30": Decimal("0.00"),
                "31_60": Decimal("0.00"),
                "61_90": Decimal("0.00"),
                "over_90": Decimal("0.00"),
            }
        )

        for item in items:
            pending = item.pending_amount or Decimal("0.00")
            if pending <= Decimal("0.00"):
                continue

            total_pending += pending
            total_count += 1

            is_overdue = False
            if item.due_date is not None:
                days_past_due = (effective_cutoff - item.due_date).days
                if days_past_due <= 0:
                    current_not_due_count += 1
                    current_not_due_amount += pending
                    bucket_key = "0_30"
                else:
                    is_overdue = True
                    overdue_count += 1
                    total_overdue += pending
                    bucket_key = cls._resolve_bucket_key(days_past_due)
            else:
                without_due_date_count += 1
                without_due_date_amount += pending
                doc_age = max(0, (effective_cutoff - item.issue_date).days)
                bucket_key = cls._resolve_bucket_key(doc_age)

            buckets[bucket_key]["count"] += 1
            buckets[bucket_key]["amount"] += pending
            if is_overdue:
                buckets[bucket_key]["overdue_count"] += 1
                buckets[bucket_key]["overdue_amount"] += pending

            p_key = (
                f"id:{item.partner_id}"
                if item.partner_id is not None
                else f"name:{item.partner_name}"
            )
            p_entry = partner_totals[p_key]
            p_entry["partner_id"] = item.partner_id
            p_entry["partner_name"] = item.partner_name
            p_entry["count"] += 1
            p_entry["total_pending"] += pending
            if is_overdue:
                p_entry["total_overdue"] += pending
            p_entry[bucket_key] += pending

        serialized_buckets = []
        for code, _ in cls.BUCKET_DEFINITIONS:
            b = buckets[code]
            amt = b["amount"]
            pct = (
                ((amt / total_pending) * Decimal("100")).quantize(Decimal("0.01"))
                if total_pending > Decimal("0.00")
                else Decimal("0.00")
            )
            serialized_buckets.append(
                {
                    "bucket": code,
                    "label": b["label"],
                    "count": b["count"],
                    "amount": str(amt),
                    "percentage": str(pct),
                    "overdue_count": b["overdue_count"],
                    "overdue_amount": str(b["overdue_amount"]),
                }
            )

        top_partners = sorted(
            partner_totals.values(),
            key=lambda row: row["total_pending"],
            reverse=True,
        )[:15]
        serialized_partners = [
            {
                "partner_id": row["partner_id"],
                "partner_name": row["partner_name"],
                "count": row["count"],
                "total_pending": str(row["total_pending"]),
                "total_overdue": str(row["total_overdue"]),
                "0_30": str(row["0_30"]),
                "31_60": str(row["31_60"]),
                "61_90": str(row["61_90"]),
                "over_90": str(row["over_90"]),
            }
            for row in top_partners
        ]

        has_missing_due_dates = without_due_date_count > 0
        business_rule_note = (
            "Documentos con fecha de vencimiento real clasificados por días de mora al corte. "
            f"{without_due_date_count} documento(s) sin fecha de vencimiento definida no se "
            "consideran vencidos y se agrupan por antigüedad desde su fecha de emisión."
            if has_missing_due_dates
            else "Todos los documentos pendientes poseen fecha de vencimiento real definida."
        )

        return {
            "cutoff_date": str(effective_cutoff),
            "total_pending": str(total_pending),
            "total_overdue": str(total_overdue),
            "total_documents": total_count,
            "overdue_documents": overdue_count,
            "current_not_due_count": current_not_due_count,
            "current_not_due_amount": str(current_not_due_amount),
            "without_due_date_count": without_due_date_count,
            "without_due_date_amount": str(without_due_date_amount),
            "has_missing_due_dates": has_missing_due_dates,
            "business_rule_note": business_rule_note,
            "buckets": serialized_buckets,
            "by_partner": serialized_partners,
        }

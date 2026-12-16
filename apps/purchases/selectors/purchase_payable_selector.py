from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from django.db.models import (
    DateField,
    DecimalField,
    F,
    Min,
    OuterRef,
    Prefetch,
    Q,
    QuerySet,
    Subquery,
    Sum,
    Value,
)
from django.db.models.functions import Coalesce, Greatest, TruncDate
from django.utils import timezone

from apps.cash.models.payment import Payment
from apps.core.enums import PaymentStatus
from apps.invoices.models import Invoice
from apps.invoices.selectors.invoice_adjustment_selector import (
    InvoiceAdjustmentSelector,
)
from apps.purchases.models import Purchase
from apps.purchases.selectors.purchase_selector import PurchaseSelector


class PurchasePayableSelector:
    """
    Selector de dominio para Cuentas por Pagar (CxP) a proveedores.

    Principios:
    - Aislamiento estricto por empresa (company_id).
    - Reutiliza PurchaseSelector.attach_payment_totals para evitar N+1.
    - No inventa fechas de vencimiento ni asume plazos arbitrarios cuando
      las facturas asociadas no tienen `due_date`.
    """

    PAYABLE_ELIGIBLE_STATUSES = (
        Purchase.Status.PENDING,
        Purchase.Status.RECEIVED,
        Purchase.Status.COMPLETED,
    )

    DUE_SOON_DAYS = 7

    @staticmethod
    def _supplier_display_name(supplier) -> str:
        if not supplier:
            return "Proveedor"
        business = (getattr(supplier, "business_name", "") or "").strip()
        if business:
            return business
        full = (
            f"{getattr(supplier, 'first_name', '') or ''} "
            f"{getattr(supplier, 'last_name', '') or ''}"
        ).strip()
        return full or getattr(supplier, "document_number", "") or f"Proveedor #{supplier.pk}"

    @staticmethod
    def _get_effective_issue_date(purchase: Purchase) -> date:
        if purchase.issue_date is not None:
            return purchase.issue_date
        if purchase.created_at is not None:
            return timezone.localtime(purchase.created_at).date()
        return timezone.localdate()

    @classmethod
    def get_payables_queryset(
        cls,
        *,
        company_id: int | None = None,
        supplier_id: int | None = None,
        financial_status: str | None = None,
        pending_only: bool | None = None,
        overdue: bool | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        search: str | None = None,
        ordering: str | None = None,
    ) -> QuerySet[Purchase]:
        """
        Retorna el queryset de compras elegibles para Cuentas por Pagar con anotaciones
        para filtros y ordenamiento server-side sin consultas N+1.
        """
        if company_id is None:
            return Purchase.objects.none()

        today = timezone.localdate()

        invoice_qs = Invoice.objects.filter(
            is_active=True,
            company_id=company_id,
        ).only(
            "id",
            "invoice_number",
            "status",
            "document_type",
            "due_date",
            "issue_date",
            "purchase_id",
            "is_active",
        )

        # Subconsulta para total pagado directo por FK (evita multiplicación cartesiana al hacer join con invoices)
        direct_paid_subquery = (
            Payment.objects.filter(
                purchase_id=OuterRef("pk"),
                status=PaymentStatus.COMPLETED,
                is_active=True,
            )
            .values("purchase_id")
            .annotate(total_paid=Sum("amount"))
            .values("total_paid")[:1]
        )

        # Subconsulta para Notas Crédito / Débito emitidas y montos reembolsados por NC
        nc_subquery = (
            Invoice.objects.filter(
                purchase_id=OuterRef("pk"),
                company_id=company_id,
                document_type=Invoice.DocumentType.CREDIT_NOTE,
                status=Invoice.Status.ISSUED,
                is_active=True,
            )
            .values("purchase_id")
            .annotate(s=Sum("total"))
            .values("s")[:1]
        )
        nd_subquery = (
            Invoice.objects.filter(
                purchase_id=OuterRef("pk"),
                company_id=company_id,
                document_type=Invoice.DocumentType.DEBIT_NOTE,
                status=Invoice.Status.ISSUED,
                is_active=True,
            )
            .values("purchase_id")
            .annotate(s=Sum("total"))
            .values("s")[:1]
        )
        refund_notes_subquery = (
            Invoice.objects.filter(
                purchase_id=OuterRef("pk"),
                company_id=company_id,
                document_type=Invoice.DocumentType.CREDIT_NOTE,
                status=Invoice.Status.ISSUED,
                is_active=True,
            )
            .values("purchase_id")
            .annotate(s=Sum("refunded_amount"))
            .values("s")[:1]
        )

        # Subconsulta para fecha de vencimiento mínima entre facturas activas no anuladas
        due_date_subquery = (
            Invoice.objects.filter(
                purchase_id=OuterRef("pk"),
                company_id=company_id,
                is_active=True,
                due_date__isnull=False,
            )
            .exclude(status=Invoice.Status.CANCELLED)
            .values("purchase_id")
            .annotate(min_due=Min("due_date"))
            .values("min_due")[:1]
        )

        qs = (
            Purchase.objects.filter(
                company_id=company_id,
                is_active=True,
                status__in=cls.PAYABLE_ELIGIBLE_STATUSES,
            )
            .select_related("supplier")
            .prefetch_related(
                Prefetch(
                    "invoices",
                    queryset=invoice_qs,
                    to_attr="prefetched_invoices",
                ),
            )
            .annotate(
                raw_paid=Coalesce(
                    Subquery(
                        direct_paid_subquery,
                        output_field=DecimalField(max_digits=14, decimal_places=2),
                    ),
                    Value(Decimal("0.00")),
                    output_field=DecimalField(max_digits=14, decimal_places=2),
                ),
                nc_total=Coalesce(
                    Subquery(
                        nc_subquery,
                        output_field=DecimalField(max_digits=14, decimal_places=2),
                    ),
                    Value(Decimal("0.00")),
                    output_field=DecimalField(max_digits=14, decimal_places=2),
                ),
                nd_total=Coalesce(
                    Subquery(
                        nd_subquery,
                        output_field=DecimalField(max_digits=14, decimal_places=2),
                    ),
                    Value(Decimal("0.00")),
                    output_field=DecimalField(max_digits=14, decimal_places=2),
                ),
                refunded_notes=Coalesce(
                    Subquery(
                        refund_notes_subquery,
                        output_field=DecimalField(max_digits=14, decimal_places=2),
                    ),
                    Value(Decimal("0.00")),
                    output_field=DecimalField(max_digits=14, decimal_places=2),
                ),
                annotated_due_date=Subquery(
                    due_date_subquery,
                    output_field=DateField(),
                ),
                effective_issue_date=Coalesce(
                    "issue_date",
                    TruncDate("created_at"),
                    output_field=DateField(),
                ),
            )
            .annotate(
                effective_total=Greatest(
                    Value(Decimal("0.00")),
                    F("total") - F("nc_total") + F("nd_total"),
                    output_field=DecimalField(max_digits=14, decimal_places=2),
                ),
                annotated_paid=Greatest(
                    Value(Decimal("0.00")),
                    F("raw_paid") - F("refunded_notes"),
                    output_field=DecimalField(max_digits=14, decimal_places=2),
                ),
            )
            .annotate(
                annotated_pending=Greatest(
                    Value(Decimal("0.00")),
                    F("effective_total") - F("annotated_paid"),
                    output_field=DecimalField(max_digits=14, decimal_places=2),
                ),
            )
        )

        if supplier_id is not None:
            qs = qs.filter(supplier_id=supplier_id)

        if date_from is not None:
            qs = qs.filter(effective_issue_date__gte=date_from)

        if date_to is not None:
            qs = qs.filter(effective_issue_date__lte=date_to)

        if search:
            q_raw = search.strip()
            if q_raw:
                q_num = q_raw.upper().replace("COMPRA", "").replace("#", "").strip()
                search_q = (
                    Q(notes__icontains=q_raw)
                    | Q(supplier__business_name__icontains=q_raw)
                    | Q(supplier__first_name__icontains=q_raw)
                    | Q(supplier__last_name__icontains=q_raw)
                    | Q(supplier__document_number__icontains=q_raw)
                    | Q(invoices__invoice_number__icontains=q_raw)
                )
                if q_num.isdigit():
                    search_q |= Q(id_purchase=int(q_num))
                qs = qs.filter(search_q)

        if overdue is True:
            qs = qs.filter(
                annotated_pending__gt=Decimal("0.00"),
                annotated_due_date__isnull=False,
                annotated_due_date__lt=today,
            )
        elif overdue is False:
            qs = qs.exclude(
                annotated_pending__gt=Decimal("0.00"),
                annotated_due_date__isnull=False,
                annotated_due_date__lt=today,
            )

        normalized_status = (financial_status or "").strip().upper()
        if normalized_status == "PAID":
            qs = qs.filter(annotated_paid__gte=F("total"))
        elif normalized_status == "PARTIAL":
            qs = qs.filter(
                annotated_paid__gt=Decimal("0.00"),
                annotated_paid__lt=F("total"),
            )
        elif normalized_status == "UNPAID":
            qs = qs.filter(
                annotated_paid__lte=Decimal("0.00"),
                total__gt=Decimal("0.00"),
            )
        elif normalized_status == "OVERDUE":
            qs = qs.filter(
                annotated_pending__gt=Decimal("0.00"),
                annotated_due_date__isnull=False,
                annotated_due_date__lt=today,
            )
        elif normalized_status == "ALL":
            pass
        elif pending_only is True or (pending_only is None and not normalized_status):
            qs = qs.filter(annotated_pending__gt=Decimal("0.00"))

        if pending_only is True and normalized_status == "ALL":
            qs = qs.filter(annotated_pending__gt=Decimal("0.00"))

        ordering_map = {
            "issue_date": "effective_issue_date",
            "-issue_date": "-effective_issue_date",
            "due_date": "annotated_due_date",
            "-due_date": "-annotated_due_date",
            "total": "total",
            "-total": "-total",
            "total_paid": "annotated_paid",
            "-total_paid": "-annotated_paid",
            "pending_balance": "annotated_pending",
            "-pending_balance": "-annotated_pending",
            "created_at": "created_at",
            "-created_at": "-created_at",
            "id_purchase": "id_purchase",
            "-id_purchase": "-id_purchase",
        }
        order_field = ordering_map.get((ordering or "").strip(), "-effective_issue_date")
        return qs.distinct().order_by(order_field, "-id_purchase")

    @classmethod
    def attach_payable_metadata(cls, purchases) -> list[Purchase]:
        """
        Enriquecimiento en batch de una página o lista de compras con:
        - total_paid (incluyendo compatibilidad legacy aislada)
        - pending_balance
        - due_date real
        - days_overdue, is_overdue
        - age_days, aging_bucket
        - financial_status (UNPAID, PARTIAL, OVERDUE, PAID)
        - document_number, purchase_number
        - payment_method (último medio de pago registrado o None)
        """
        pur_list = list(purchases)
        if not pur_list:
            return []

        PurchaseSelector.attach_payment_totals(pur_list)

        pur_ids = [p.id_purchase for p in pur_list if p and hasattr(p, "id_purchase")]
        adj_map = InvoiceAdjustmentSelector.get_purchase_adjustment_map(pur_ids)
        last_payment_method_map: dict[int, str] = {}
        if pur_ids:
            recent_payments = (
                Payment.objects.filter(
                    purchase_id__in=pur_ids,
                    status=PaymentStatus.COMPLETED,
                    is_active=True,
                )
                .order_by("purchase_id", "-created_at", "-id_payment")
                .values("purchase_id", "payment_method")
            )
            for row in recent_payments:
                pid = row["purchase_id"]
                if pid not in last_payment_method_map:
                    last_payment_method_map[pid] = row["payment_method"]

        today = timezone.localdate()

        for pur in pur_list:
            adj = adj_map.get(pur.id_purchase, {})
            nc_total = adj.get("credit_notes_total", Decimal("0.00"))
            nd_total = adj.get("debit_notes_total", Decimal("0.00"))
            refunded_notes = adj.get("refunded_notes_total", Decimal("0.00"))

            orig_total = pur.total or Decimal("0.00")
            total = max(Decimal("0.00"), orig_total - nc_total + nd_total)
            raw_paid = getattr(pur, "_cached_paid", Decimal("0.00")) or Decimal("0.00")
            paid = max(Decimal("0.00"), raw_paid - refunded_notes)
            diff = total - paid
            pending = diff if diff > Decimal("0.00") else Decimal("0.00")

            invoices = getattr(pur, "prefetched_invoices", None)
            if invoices is None:
                invoices = list(
                    pur.invoices.filter(is_active=True).only(
                        "id",
                        "invoice_number",
                        "status",
                        "document_type",
                        "due_date",
                        "is_active",
                    )
                )

            active_invoices = [
                inv
                for inv in invoices
                if getattr(inv, "is_active", True)
                and getattr(inv, "status", "") != Invoice.Status.CANCELLED
            ]
            formal_purchase_inv = next(
                (
                    inv
                    for inv in active_invoices
                    if inv.document_type == Invoice.DocumentType.PURCHASE_INVOICE
                ),
                active_invoices[0] if active_invoices else None,
            )

            due_dates = [
                inv.due_date
                for inv in active_invoices
                if getattr(inv, "due_date", None) is not None
            ]
            due_date = min(due_dates) if due_dates else None

            is_overdue = bool(
                due_date is not None
                and due_date < today
                and pending > Decimal("0.00")
            )
            days_overdue = (
                max(0, (today - due_date).days)
                if is_overdue and due_date is not None
                else 0
            )

            eff_issue = cls._get_effective_issue_date(pur)
            age_days = max(0, (today - eff_issue).days)

            # Para aging en fila: si tiene vencimiento real vencido, usar mora; si no, antigüedad documental
            aging_ref_days = days_overdue if is_overdue else age_days
            if aging_ref_days <= 30:
                aging_bucket = "0-30"
            elif aging_ref_days <= 60:
                aging_bucket = "31-60"
            elif aging_ref_days <= 90:
                aging_bucket = "61-90"
            else:
                aging_bucket = "90+"

            if pending <= Decimal("0.00") and (
                total > Decimal("0.00") or nc_total > Decimal("0.00")
            ):
                fin_status = "PAID"
            elif is_overdue:
                fin_status = "OVERDUE"
            elif paid > Decimal("0.00"):
                fin_status = "PARTIAL"
            else:
                fin_status = "UNPAID"

            purchase_number = f"COMPRA #{pur.id_purchase}"
            doc_number = (
                formal_purchase_inv.invoice_number
                if formal_purchase_inv is not None
                else purchase_number
            )

            pur._cached_payable_info = {
                "purchase_number": purchase_number,
                "document_number": doc_number,
                "supplier_name": cls._supplier_display_name(
                    getattr(pur, "supplier", None)
                ),
                "issue_date": eff_issue,
                "due_date": due_date,
                "total_paid": paid,
                "pending_balance": pending,
                "days_overdue": days_overdue,
                "age_days": age_days,
                "aging_bucket": aging_bucket,
                "is_overdue": is_overdue,
                "financial_status": fin_status,
                "payment_method": last_payment_method_map.get(pur.id_purchase),
            }

        return pur_list

    @classmethod
    def get_payables_summary(
        cls,
        *,
        company_id: int | None,
        supplier_id: int | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        search: str | None = None,
    ) -> dict:
        """
        Calcula indicadores consolidados de Cuentas por Pagar para la empresa.
        """
        if company_id is None:
            return cls._empty_summary()

        qs = cls.get_payables_queryset(
            company_id=company_id,
            supplier_id=supplier_id,
            pending_only=True,
            date_from=date_from,
            date_to=date_to,
            search=search,
        )
        rows = cls.attach_payable_metadata(qs)

        today = timezone.localdate()
        due_soon_limit = today + timedelta(days=cls.DUE_SOON_DAYS)

        total_pending = Decimal("0.00")
        total_overdue = Decimal("0.00")
        due_soon_total = Decimal("0.00")
        due_soon_count = 0
        active_count = 0
        overdue_count = 0
        without_due_date_count = 0
        without_due_date_total = Decimal("0.00")
        supplier_ids: set[int] = set()

        buckets = {
            "0_30": {"label": "0-30 días", "count": 0, "amount": Decimal("0.00")},
            "31_60": {"label": "31-60 días", "count": 0, "amount": Decimal("0.00")},
            "61_90": {"label": "61-90 días", "count": 0, "amount": Decimal("0.00")},
            "over_90": {"label": "+90 días", "count": 0, "amount": Decimal("0.00")},
        }

        for pur in rows:
            info = getattr(pur, "_cached_payable_info", {})
            pending = info.get("pending_balance", Decimal("0.00"))
            if pending <= Decimal("0.00"):
                continue

            active_count += 1
            total_pending += pending
            if pur.supplier_id:
                supplier_ids.add(pur.supplier_id)

            due_date = info.get("due_date")
            if info.get("is_overdue"):
                overdue_count += 1
                total_overdue += pending

            if due_date is None:
                without_due_date_count += 1
                without_due_date_total += pending
            elif today <= due_date <= due_soon_limit:
                due_soon_count += 1
                due_soon_total += pending

            bucket_code = info.get("aging_bucket", "0-30")
            key = {
                "0-30": "0_30",
                "31-60": "31_60",
                "61-90": "61_90",
                "90+": "over_90",
            }.get(bucket_code, "0_30")
            buckets[key]["count"] += 1
            buckets[key]["amount"] += pending

        aging_distribution = []
        for code, bdata in buckets.items():
            amt = bdata["amount"]
            pct = (
                ((amt / total_pending) * Decimal("100")).quantize(Decimal("0.01"))
                if total_pending > Decimal("0.00")
                else Decimal("0.00")
            )
            aging_distribution.append(
                {
                    "bucket": code,
                    "label": bdata["label"],
                    "count": bdata["count"],
                    "amount": str(amt),
                    "percentage": str(pct),
                }
            )

        return {
            "total_pending": str(total_pending),
            "total_overdue": str(total_overdue),
            "due_soon_total": str(due_soon_total),
            "due_soon_count": due_soon_count,
            "due_soon_days": cls.DUE_SOON_DAYS,
            "suppliers_with_balance": len(supplier_ids),
            "active_payables_count": active_count,
            "overdue_count": overdue_count,
            "without_due_date_count": without_due_date_count,
            "without_due_date_total": str(without_due_date_total),
            "aging_distribution": aging_distribution,
            "cutoff_date": str(today),
        }

    @classmethod
    def get_total_pending_payables(cls, *, company_id: int | None) -> Decimal:
        """
        Retorna el saldo total pendiente por pagar a proveedores de la empresa.
        Reutilizable desde FinanceDashboardSelector y SidebarCountersSelector.
        """
        if company_id is None:
            return Decimal("0.00")
        qs = cls.get_payables_queryset(company_id=company_id, pending_only=True)
        rows = list(qs)
        PurchaseSelector.attach_payment_totals(rows)
        total = Decimal("0.00")
        for pur in rows:
            paid = getattr(pur, "_cached_paid", Decimal("0.00")) or Decimal("0.00")
            diff = (pur.total or Decimal("0.00")) - paid
            if diff > Decimal("0.00"):
                total += diff
        return total

    @classmethod
    def get_payables_aging(
        cls,
        *,
        company_id: int | None,
        supplier_id: int | None = None,
        cutoff_date: date | None = None,
    ) -> dict:
        """
        Calcula el envejecimiento (aging) de cuentas por pagar por buckets
        (0-30, 31-60, 61-90, +90 días) usando fechas reales de vencimiento.
        """
        from apps.finance.selectors.aging_selector import (
            AgingDocumentItem,
            FinancialAgingSelector,
        )

        if company_id is None:
            return FinancialAgingSelector.compute_aging([], cutoff_date=cutoff_date)

        qs = cls.get_payables_queryset(
            company_id=company_id,
            supplier_id=supplier_id,
            pending_only=True,
        )
        rows = cls.attach_payable_metadata(qs)

        items: list[AgingDocumentItem] = []
        for pur in rows:
            info = getattr(pur, "_cached_payable_info", {})
            pending = info.get("pending_balance", Decimal("0.00"))
            if pending <= Decimal("0.00"):
                continue

            items.append(
                AgingDocumentItem(
                    document_id=pur.id_purchase,
                    document_number=info.get("document_number", f"COMPRA #{pur.id_purchase}"),
                    partner_id=pur.supplier_id,
                    partner_name=info.get("supplier_name", "Proveedor"),
                    issue_date=info.get("issue_date") or cls._get_effective_issue_date(pur),
                    due_date=info.get("due_date"),
                    pending_amount=pending,
                )
            )

        return FinancialAgingSelector.compute_aging(
            items,
            cutoff_date=cutoff_date,
            partner_label="Proveedor",
        )

    @classmethod
    def _empty_summary(cls) -> dict:
        return {
            "total_pending": "0.00",
            "total_overdue": "0.00",
            "due_soon_total": "0.00",
            "due_soon_count": 0,
            "due_soon_days": cls.DUE_SOON_DAYS,
            "suppliers_with_balance": 0,
            "active_payables_count": 0,
            "overdue_count": 0,
            "without_due_date_count": 0,
            "without_due_date_total": "0.00",
            "aging_distribution": [
                {
                    "bucket": "0_30",
                    "label": "0-30 días",
                    "count": 0,
                    "amount": "0.00",
                    "percentage": "0.00",
                },
                {
                    "bucket": "31_60",
                    "label": "31-60 días",
                    "count": 0,
                    "amount": "0.00",
                    "percentage": "0.00",
                },
                {
                    "bucket": "61_90",
                    "label": "61-90 días",
                    "count": 0,
                    "amount": "0.00",
                    "percentage": "0.00",
                },
                {
                    "bucket": "over_90",
                    "label": "+90 días",
                    "count": 0,
                    "amount": "0.00",
                    "percentage": "0.00",
                },
            ],
            "cutoff_date": str(timezone.localdate()),
        }

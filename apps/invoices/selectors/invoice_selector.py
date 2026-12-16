from django.db.models import Q, QuerySet
from django.shortcuts import get_object_or_404

from apps.core.selectors.base_selector import BaseSelector
from apps.invoices.models import Invoice


class InvoiceSelector(BaseSelector[Invoice]):
    """
    Selector encargado de las consultas de facturas.
    """

    def __init__(self):
        super().__init__(Invoice)

    def get_queryset(
        self,
        include_deleted: bool = False,
        company_id: int | None = None,
    ) -> QuerySet[Invoice]:
        """
        Retorna el queryset optimizando relaciones de plantilla, origen y detalle.
        """
        return (
            super()
            .get_queryset(include_deleted=include_deleted, company_id=company_id)
            .select_related(
                "template",
                "company",
                "purchase",
                "purchase__supplier",
                "sale",
                "sale__customer",
                "origin_invoice",
                "created_by",
            )
            .prefetch_related("items", "items__product")
            .order_by("-created_at")
        )

    @staticmethod
    def get_invoices(company_id: int | None = None) -> QuerySet[Invoice]:
        return InvoiceSelector().get_all(company_id=company_id)

    @staticmethod
    def attach_payment_totals(invoices) -> None:
        """
        Pre-calcula la información de pago para una lista de facturas en batch,
        eliminando el problema N+1 en InvoiceSerializer.
        """
        import re
        from collections import defaultdict
        from decimal import Decimal

        from django.db.models import Sum

        from apps.cash.models.payment import Payment

        inv_list = list(invoices)
        if not inv_list:
            return

        sale_ids = {
            inv.sale_id for inv in inv_list if inv and getattr(inv, "sale_id", None)
        }
        pur_by_id = {
            inv.purchase_id: getattr(inv, "company_id", None)
            for inv in inv_list
            if inv and getattr(inv, "purchase_id", None)
        }
        pur_ids = set(pur_by_id.keys())

        # 1. Pagos por ventas (directo por sale_id)
        sale_payments = {}
        if sale_ids:
            qs_sales = (
                Payment.objects.filter(
                    sale_id__in=sale_ids,
                    status=Payment.PaymentStatus.COMPLETED,
                    is_active=True,
                )
                .values("sale_id")
                .annotate(total=Sum("amount"))
            )
            sale_payments = {p["sale_id"]: p["total"] for p in qs_sales}

        # 2. Pagos por compras (purchase_id directo o prefijo legacy aislado por empresa)
        pur_payments = defaultdict(Decimal)
        if pur_ids:
            company_ids = {cid for cid in pur_by_id.values() if cid is not None}
            legacy_filter = Q(purchase__isnull=True) & Q(
                reference__startswith="COMPRA #"
            )
            if company_ids:
                legacy_filter &= Q(
                    cash_movements__cash_session__company_id__in=company_ids
                ) | (
                    Q(cash_movements__isnull=True)
                    & (Q(sale__isnull=True) | Q(sale__company_id__in=company_ids))
                )

            purchase_ref_re = re.compile(r"^COMPRA #(\d+)(?:\D|$)")
            relevant = (
                Payment.objects.filter(
                    Q(purchase_id__in=pur_ids) | legacy_filter,
                    status=Payment.PaymentStatus.COMPLETED,
                    is_active=True,
                )
                .distinct()
                .values(
                    "id_payment",
                    "purchase_id",
                    "reference",
                    "amount",
                    "cash_movements__cash_session__company_id",
                    "sale__company_id",
                )
            )
            seen = set()
            for p in relevant:
                pay_pk = p.get("id_payment")
                if pay_pk in seen:
                    continue
                seen.add(pay_pk)
                direct_pid = p.get("purchase_id")
                if direct_pid and direct_pid in pur_ids:
                    pur_payments[direct_pid] += p["amount"]
                else:
                    ref = p.get("reference") or ""
                    m = purchase_ref_re.match(ref)
                    if m:
                        pid = int(m.group(1))
                        if pid in pur_ids:
                            expected_cid = pur_by_id.get(pid)
                            pay_cid = p.get("cash_movements__cash_session__company_id")
                            sale_cid = p.get("sale__company_id")
                            if expected_cid is None or (
                                pay_cid in (None, expected_cid)
                                and sale_cid in (None, expected_cid)
                            ):
                                pur_payments[pid] += p["amount"]

        # 3. Asignar _cached_payment_info
        from apps.invoices.selectors.invoice_adjustment_selector import (
            InvoiceAdjustmentSelector,
        )

        sale_adj = InvoiceAdjustmentSelector.get_sale_adjustment_map(list(sale_ids))
        pur_adj = InvoiceAdjustmentSelector.get_purchase_adjustment_map(list(pur_ids))

        for inv in inv_list:
            if inv.document_type in (
                Invoice.DocumentType.CREDIT_NOTE,
                Invoice.DocumentType.DEBIT_NOTE,
            ):
                inv._cached_payment_info = {
                    "total_paid": inv.refunded_amount or Decimal("0.00"),
                    "pending_balance": Decimal("0.00"),
                    "payment_status": "ADJUSTMENT",
                }
                continue

            paid = Decimal("0.00")
            effective_total = inv.total
            if inv.purchase_id:
                adj = pur_adj.get(inv.purchase_id, {})
                paid = max(
                    Decimal("0.00"),
                    pur_payments.get(inv.purchase_id, Decimal("0.00"))
                    - adj.get("refunded_notes_total", Decimal("0.00")),
                )
                effective_total = max(
                    Decimal("0.00"),
                    inv.total
                    - adj.get("credit_notes_total", Decimal("0.00"))
                    + adj.get("debit_notes_total", Decimal("0.00")),
                )
            elif inv.sale_id:
                adj = sale_adj.get(inv.sale_id, {})
                paid = max(
                    Decimal("0.00"),
                    sale_payments.get(inv.sale_id, Decimal("0.00"))
                    - adj.get("refunded_notes_total", Decimal("0.00")),
                )
                effective_total = max(
                    Decimal("0.00"),
                    inv.total
                    - adj.get("credit_notes_total", Decimal("0.00"))
                    + adj.get("debit_notes_total", Decimal("0.00")),
                )

            diff = effective_total - paid
            pending = diff if diff > Decimal("0.00") else Decimal("0.00")
            if pending <= Decimal("0.00") and (
                effective_total > Decimal("0.00") or paid > Decimal("0.00")
            ):
                p_status = "PAID"
            elif paid > Decimal("0.00"):
                p_status = "PARTIAL"
            else:
                p_status = "UNPAID"

            inv._cached_payment_info = {
                "total_paid": paid,
                "pending_balance": pending,
                "payment_status": p_status,
            }

    @staticmethod
    def get_active_invoices(company_id: int | None = None) -> QuerySet[Invoice]:
        """
        Retorna únicamente las facturas activas.
        """
        return InvoiceSelector().get_active(company_id=company_id)

    @staticmethod
    def invoice_exists(*, invoice_number: str, company_id: int | None = None) -> bool:
        """
        Verifica si existe una factura por su número.
        """
        filters = {"invoice_number": invoice_number}
        if company_id is not None:
            filters["company_id"] = company_id
        return InvoiceSelector().exists(**filters)

    @staticmethod
    def get_by_id(
        invoice_id: int,
        include_deleted: bool = False,
        company_id: int | None = None,
    ) -> Invoice:
        return get_object_or_404(
            InvoiceSelector().get_queryset(
                include_deleted=include_deleted,
                company_id=company_id,
            ),
            id=invoice_id,
        )

    @staticmethod
    def get_by_number(
        invoice_number: str,
        company_id: int | None = None,
    ) -> Invoice:
        return get_object_or_404(
            InvoiceSelector().get_queryset(company_id=company_id),
            invoice_number=invoice_number,
        )

    @staticmethod
    def filter_invoices(
        *,
        document_type: str | None = None,
        status: str | None = None,
        is_active: bool | None = None,
        purchase: int | None = None,
        sale: int | None = None,
        origin_invoice: int | None = None,
        origin_scope: str | None = None,
        invoice_number: str | None = None,
        issue_date: str | None = None,
        customer: str | None = None,
        company_id: int | None = None,
    ) -> QuerySet[Invoice]:
        from datetime import date

        queryset = InvoiceSelector().get_queryset(company_id=company_id)

        if document_type:
            queryset = queryset.filter(document_type=document_type)

        if status:
            queryset = queryset.filter(status=status)

        if is_active is not None:
            queryset = queryset.filter(is_active=is_active)

        if purchase is not None:
            queryset = queryset.filter(purchase_id=purchase)

        if sale is not None:
            queryset = queryset.filter(sale_id=sale)

        if origin_invoice is not None:
            queryset = queryset.filter(origin_invoice_id=origin_invoice)

        if origin_scope:
            scope = origin_scope.strip().lower()
            if scope == "sale":
                queryset = queryset.filter(sale__isnull=False)
            elif scope == "purchase":
                queryset = queryset.filter(purchase__isnull=False)

        if invoice_number:
            queryset = queryset.filter(
                invoice_number__icontains=invoice_number,
            )

        if issue_date:
            try:
                parsed_date = date.fromisoformat(issue_date.strip())
                queryset = queryset.filter(issue_date=parsed_date)
            except ValueError:
                pass

        if customer:
            q_cust = customer.strip()
            if q_cust:
                queryset = queryset.filter(
                    Q(sale__customer__business_name__icontains=q_cust)
                    | Q(sale__customer__first_name__icontains=q_cust)
                    | Q(sale__customer__last_name__icontains=q_cust)
                    | Q(sale__customer__document_number__icontains=q_cust)
                )

        return queryset

    @staticmethod
    def get_for_sale(sale_id: int) -> QuerySet[Invoice]:
        """Retorna las facturas asociadas a una venta."""

        return InvoiceSelector.filter_invoices(sale=sale_id)

    @staticmethod
    def get_for_purchase(purchase_id: int) -> QuerySet[Invoice]:
        """Retorna las facturas asociadas a una compra."""

        return InvoiceSelector.filter_invoices(purchase=purchase_id)

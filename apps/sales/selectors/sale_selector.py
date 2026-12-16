from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from django.db.models import (
    DecimalField,
    F,
    OuterRef,
    Prefetch,
    Q,
    QuerySet,
    Subquery,
    Sum,
    Value,
)
from django.db.models.functions import Coalesce, Greatest
from django.shortcuts import get_object_or_404
from django.utils import timezone

from apps.core.enums import PaymentMethod, PaymentStatus
from apps.core.selectors.base_selector import BaseSelector
from apps.invoices.models import Invoice
from apps.invoices.selectors.invoice_adjustment_selector import (
    InvoiceAdjustmentSelector,
)
from apps.sales.models import Sale, SaleDetail


class SaleSelector(BaseSelector[Sale]):
    """
    Selector encargado de realizar consultas de lectura relacionadas
    con las ventas.

    La clase no modifica información y no contiene lógica de
    persistencia.
    """

    def __init__(self):
        super().__init__(Sale)

    def get_queryset(
        self, include_deleted: bool = False, company_id: Any = None
    ) -> QuerySet[Sale]:
        """
        Retorna el queryset base de ventas optimizando las relaciones
        con cliente, usuario, detalles de productos y facturas asociadas.
        """
        invoice_qs = (
            Invoice.all_objects.all()
            if include_deleted
            else Invoice.objects.filter(is_active=True).only(
                "id",
                "sale_id",
                "invoice_number",
                "status",
                "document_type",
                "due_date",
                "is_active",
            )
        )
        return (
            super()
            .get_queryset(include_deleted=include_deleted, company_id=company_id)
            .select_related(
                "customer",
                "user",
            )
            .prefetch_related(
                "details__product",
                Prefetch(
                    "invoices",
                    queryset=invoice_qs,
                    to_attr="prefetched_invoices",
                ),
            )
            .order_by("-created_at")
        )

    @staticmethod
    def get_all(
        qs=None, include_deleted: bool = False, company_id: Any = None
    ) -> QuerySet[Sale]:
        """
        Obtiene todas las ventas activas confinado al tenant correspondiente.
        """
        if qs is not None:
            base = qs.filter(is_active=True) if not include_deleted else qs
            if company_id is not None:
                base = base.filter(company_id=company_id)
            return base
        return (
            SaleSelector().get_queryset(
                include_deleted=include_deleted, company_id=company_id
            )
            if include_deleted
            else SaleSelector()
            .get_queryset(company_id=company_id)
            .filter(is_active=True)
        )

    @staticmethod
    def get_by_id(
        sale_id: int, include_deleted: bool = False, company_id: Any = None
    ) -> Sale:
        """
        Obtiene una venta por su identificador asegurando aislamiento tenant.
        """
        return get_object_or_404(
            SaleSelector().get_queryset(
                include_deleted=include_deleted, company_id=company_id
            ),
            id_sale=sale_id,
        )

    @staticmethod
    def get_by_sale_number(sale_number: str, company_id: Any = None) -> Sale | None:
        """
        Obtiene una venta mediante su número de venta.
        """
        qs = Sale.objects.filter(
            sale_number=sale_number,
            is_active=True,
        )
        if company_id is not None:
            qs = qs.filter(company_id=company_id)

        return (
            qs.select_related(
                "customer",
                "user",
            )
            .prefetch_related(
                "details__product",
                Prefetch(
                    "invoices",
                    queryset=Invoice.objects.filter(is_active=True).only(
                        "id",
                        "sale_id",
                        "invoice_number",
                        "status",
                        "document_type",
                        "due_date",
                        "is_active",
                    ),
                    to_attr="prefetched_invoices",
                ),
            )
            .first()
        )

    @staticmethod
    def get_details(sale_id: int) -> QuerySet[SaleDetail]:
        """
        Obtiene los detalles activos de una venta.
        """
        return (
            SaleDetail.objects.filter(
                sale_id=sale_id,
                is_active=True,
            )
            .select_related("product")
            .order_by("id_sale_detail")
        )

    @staticmethod
    def exists_by_sale_number(sale_number: str, company_id: Any = None) -> bool:
        """
        Comprueba si existe una venta con el número indicado.
        """
        qs = Sale.objects.filter(sale_number=sale_number)
        if company_id is not None:
            qs = qs.filter(company_id=company_id)
        return qs.exists()

    @staticmethod
    def attach_payment_totals(sales) -> None:
        """
        Pre-calcula totales cobrados, saldo pendiente, vencimiento y estado financiero
        en batch SQL para evitar consultas N+1 en listados de ventas y cartera.
        """
        from apps.cash.models.payment import Payment

        sale_list = list(sales)
        if not sale_list:
            return

        sale_ids = [s.id_sale for s in sale_list if s]
        paid_map: dict[int, Decimal] = {}
        refunded_sale_ids: set[int] = set()
        adj_map: dict[int, dict[str, Decimal]] = {}

        if sale_ids:
            agg = (
                Payment.objects.filter(
                    sale_id__in=sale_ids,
                    status=PaymentStatus.COMPLETED,
                    is_active=True,
                )
                .values("sale_id")
                .annotate(total=Sum("amount"))
            )
            paid_map = {row["sale_id"]: row["total"] or Decimal("0.00") for row in agg}
            refunded_sale_ids = set(
                Payment.objects.filter(
                    sale_id__in=sale_ids,
                    status=PaymentStatus.REFUNDED,
                    is_active=True,
                ).values_list("sale_id", flat=True)
            )
            adj_map = InvoiceAdjustmentSelector.get_sale_adjustment_map(sale_ids)

        today = timezone.localdate()
        for sale in sale_list:
            raw_paid = paid_map.get(sale.id_sale, Decimal("0.00"))
            adj = adj_map.get(sale.id_sale, {})
            nc_total = adj.get("credit_notes_total", Decimal("0.00"))
            nd_total = adj.get("debit_notes_total", Decimal("0.00"))
            refunded_notes = adj.get("refunded_notes_total", Decimal("0.00"))

            orig_total = sale.total or Decimal("0.00")
            effective_total = max(Decimal("0.00"), orig_total - nc_total + nd_total)
            total_paid = max(Decimal("0.00"), raw_paid - refunded_notes)
            diff = effective_total - total_paid
            pending_balance = (
                Decimal("0.00")
                if sale.status == Sale.SaleStatus.CANCELLED
                else (diff if diff > Decimal("0.00") else Decimal("0.00"))
            )
            invoices = getattr(sale, "prefetched_invoices", None)
            if invoices is None:
                invoices = sale.invoices.filter(is_active=True)
            due_dates = [
                inv.due_date
                for inv in invoices
                if getattr(inv, "due_date", None) is not None
                and getattr(inv, "status", "") != Invoice.Status.CANCELLED
            ]
            due_date = min(due_dates) if due_dates else None
            is_overdue = bool(
                due_date
                and due_date < today
                and pending_balance > Decimal("0.00")
                and sale.status == Sale.SaleStatus.COMPLETED
            )

            if sale.status == Sale.SaleStatus.CANCELLED:
                fin_status = (
                    "REFUNDED" if sale.id_sale in refunded_sale_ids else "CANCELLED"
                )
            elif pending_balance <= Decimal("0.00") and (
                effective_total > Decimal("0.00") or nc_total > Decimal("0.00")
            ):
                fin_status = "PAID"
            elif total_paid > Decimal("0.00"):
                fin_status = "PARTIAL"
            elif is_overdue:
                fin_status = "OVERDUE"
            else:
                fin_status = "PENDING"

            sale._cached_payment_info = {
                "total_paid": total_paid,
                "pending_balance": pending_balance,
                "credit_notes_total": nc_total,
                "debit_notes_total": nd_total,
                "effective_total": effective_total,
                "due_date": str(due_date) if due_date else None,
                "is_overdue": is_overdue,
                "financial_status": fin_status,
            }

    @staticmethod
    def filter_sales(
        *,
        customer_id: int | None = None,
        customer: str | None = None,
        sale_number: str | None = None,
        sale_type: str | None = None,
        payment_method: str | None = None,
        status: str | None = None,
        invoice_number: str | None = None,
        invoice_status: str | None = None,
        sale_date: str | None = None,
        subtotal: str | None = None,
        total: str | None = None,
        is_active: bool | None = True,
        company_id: int | None = None,
    ) -> QuerySet[Sale]:
        """
        Retorna ventas aplicando filtros server-side confinados a la empresa.
        """
        queryset = SaleSelector.get_all(company_id=company_id)

        if customer_id is not None:
            queryset = queryset.filter(customer_id=customer_id)

        if customer:
            q_cust = customer.strip()
            if q_cust:
                queryset = queryset.filter(
                    Q(customer__business_name__icontains=q_cust)
                    | Q(customer__first_name__icontains=q_cust)
                    | Q(customer__last_name__icontains=q_cust)
                    | Q(customer__document_number__icontains=q_cust)
                )

        if sale_number:
            q_num = sale_number.strip().lstrip("#")
            if q_num:
                if q_num.isdigit():
                    queryset = queryset.filter(
                        Q(sale_number__icontains=q_num) | Q(id_sale=int(q_num))
                    )
                else:
                    queryset = queryset.filter(sale_number__icontains=q_num)

        if sale_type:
            queryset = queryset.filter(sale_type=sale_type)

        if payment_method:
            queryset = queryset.filter(payment_method=payment_method)

        if status:
            queryset = queryset.filter(status=status)

        if sale_date:
            try:
                parsed_date = date.fromisoformat(sale_date.strip())
                queryset = queryset.filter(sale_date__date=parsed_date)
            except ValueError:
                pass

        for field_name, raw_val in (("subtotal", subtotal), ("total", total)):
            if raw_val:
                cleaned = raw_val.strip().replace("$", "").replace(",", "")
                try:
                    num = Decimal(cleaned)
                    queryset = queryset.filter(**{field_name: num})
                except (InvalidOperation, ValueError):
                    pass

        if invoice_number:
            queryset = queryset.filter(
                invoices__invoice_number__icontains=invoice_number,
            )

        if invoice_status:
            queryset = queryset.filter(
                invoices__status=invoice_status,
            )

        if is_active is not None:
            queryset = queryset.filter(is_active=is_active)

        return queryset.distinct().order_by("-created_at")

    @staticmethod
    def get_receivables_queryset(
        *,
        company_id: int | None = None,
        customer_id: int | None = None,
        overdue: bool | None = None,
        financial_status: str | None = None,
        search: str | None = None,
    ) -> QuerySet[Sale]:
        """
        Retorna el queryset de cartera (ventas a crédito o con saldo pendiente),
        incluyendo tanto facturas SALE_INVOICE como tickets POS_TICKET.
        """
        from apps.cash.models.payment import Payment

        paid_subquery = (
            Payment.objects.filter(
                sale_id=OuterRef("pk"),
                status=PaymentStatus.COMPLETED,
                is_active=True,
            )
            .values("sale_id")
            .annotate(s=Sum("amount"))
            .values("s")[:1]
        )
        nc_subquery = (
            Invoice.objects.filter(
                sale_id=OuterRef("pk"),
                document_type=Invoice.DocumentType.CREDIT_NOTE,
                status=Invoice.Status.ISSUED,
                is_active=True,
            )
            .values("sale_id")
            .annotate(s=Sum("total"))
            .values("s")[:1]
        )
        nd_subquery = (
            Invoice.objects.filter(
                sale_id=OuterRef("pk"),
                document_type=Invoice.DocumentType.DEBIT_NOTE,
                status=Invoice.Status.ISSUED,
                is_active=True,
            )
            .values("sale_id")
            .annotate(s=Sum("total"))
            .values("s")[:1]
        )
        refund_subquery = (
            Invoice.objects.filter(
                sale_id=OuterRef("pk"),
                document_type=Invoice.DocumentType.CREDIT_NOTE,
                status=Invoice.Status.ISSUED,
                is_active=True,
            )
            .values("sale_id")
            .annotate(s=Sum("refunded_amount"))
            .values("s")[:1]
        )

        qs = (
            SaleSelector()
            .get_queryset(company_id=company_id)
            .filter(status=Sale.SaleStatus.COMPLETED, is_active=True)
            .annotate(
                raw_paid=Coalesce(
                    Subquery(
                        paid_subquery,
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
                        refund_subquery,
                        output_field=DecimalField(max_digits=14, decimal_places=2),
                    ),
                    Value(Decimal("0.00")),
                    output_field=DecimalField(max_digits=14, decimal_places=2),
                ),
            )
            .annotate(
                effective_total=Greatest(
                    Value(Decimal("0.00")),
                    F("total") - F("nc_total") + F("nd_total"),
                    output_field=DecimalField(max_digits=14, decimal_places=2),
                ),
                paid_amount=Greatest(
                    Value(Decimal("0.00")),
                    F("raw_paid") - F("refunded_notes"),
                    output_field=DecimalField(max_digits=14, decimal_places=2),
                ),
            )
            .filter(
                Q(payment_method=PaymentMethod.CREDIT)
                | Q(paid_amount__lt=F("effective_total"))
            )
        )

        if customer_id is not None:
            qs = qs.filter(customer_id=customer_id)

        if search:
            q = search.strip()
            if q:
                qs = qs.filter(
                    Q(sale_number__icontains=q)
                    | Q(customer__business_name__icontains=q)
                    | Q(customer__first_name__icontains=q)
                    | Q(customer__last_name__icontains=q)
                    | Q(customer__document_number__icontains=q)
                    | Q(invoices__invoice_number__icontains=q)
                )

        today = timezone.localdate()
        if overdue is True:
            qs = qs.filter(
                paid_amount__lt=F("effective_total"),
                invoices__is_active=True,
                invoices__due_date__lt=today,
            )
        elif overdue is False:
            qs = qs.exclude(
                paid_amount__lt=F("effective_total"),
                invoices__is_active=True,
                invoices__due_date__lt=today,
            )

        if financial_status:
            f_stat = financial_status.strip().upper()
            if f_stat == "PAID":
                qs = qs.filter(paid_amount__gte=F("effective_total"))
            elif f_stat == "PARTIAL":
                qs = qs.filter(
                    paid_amount__gt=Decimal("0.00"),
                    paid_amount__lt=F("effective_total"),
                )
            elif f_stat == "PENDING":
                qs = qs.filter(
                    paid_amount=Decimal("0.00"),
                    paid_amount__lt=F("effective_total"),
                )
            elif f_stat == "OVERDUE":
                qs = qs.filter(
                    paid_amount__lt=F("effective_total"),
                    invoices__is_active=True,
                    invoices__due_date__lt=today,
                )

        return qs.distinct().order_by("-created_at")

    @staticmethod
    def get_receivables_summary(qs: QuerySet[Sale]) -> dict:
        """
        Calcula métricas agregadas de cartera sobre el queryset filtrado.
        """
        rows = list(qs)
        SaleSelector.attach_payment_totals(rows)
        total_receivables = Decimal("0.00")
        overdue_receivables = Decimal("0.00")
        active_accounts_count = 0
        overdue_count = 0
        customer_ids: set[int] = set()

        for sale in rows:
            info = getattr(sale, "_cached_payment_info", {})
            pending = info.get("pending_balance", Decimal("0.00"))
            if pending > Decimal("0.00"):
                total_receivables += pending
                active_accounts_count += 1
                if sale.customer_id:
                    customer_ids.add(sale.customer_id)
                if info.get("is_overdue"):
                    overdue_receivables += pending
                    overdue_count += 1

        return {
            "total_receivables": str(total_receivables),
            "overdue_receivables": str(overdue_receivables),
            "active_accounts_count": active_accounts_count,
            "overdue_count": overdue_count,
            "customers_with_debt": len(customer_ids),
        }

    @staticmethod
    def get_receivables_aging(
        *,
        company_id: int | None,
        customer_id: int | None = None,
        cutoff_date: date | None = None,
    ) -> dict:
        """
        Calcula el envejecimiento (aging) de cartera de cuentas por cobrar por buckets
        (0-30, 31-60, 61-90, +90 días) con base en fechas reales de vencimiento.
        """
        from apps.finance.selectors.aging_selector import (
            AgingDocumentItem,
            FinancialAgingSelector,
        )

        if company_id is None:
            return FinancialAgingSelector.compute_aging([], cutoff_date=cutoff_date)

        qs = SaleSelector.get_receivables_queryset(
            company_id=company_id,
            customer_id=customer_id,
        )
        rows = list(qs)
        SaleSelector.attach_payment_totals(rows)

        items: list[AgingDocumentItem] = []
        for sale in rows:
            info = getattr(sale, "_cached_payment_info", {})
            pending = info.get("pending_balance", Decimal("0.00"))
            if pending <= Decimal("0.00"):
                continue

            due_str = info.get("due_date")
            due_dt = date.fromisoformat(due_str) if due_str else None
            issue_dt = (
                timezone.localtime(sale.sale_date).date()
                if sale.sale_date
                else timezone.localtime(sale.created_at).date()
            )
            cust = sale.customer
            cust_name = (
                (
                    getattr(cust, "business_name", None)
                    or f"{getattr(cust, 'first_name', '') or ''} {getattr(cust, 'last_name', '') or ''}".strip()
                    or getattr(cust, "document_number", None)
                )
                if cust
                else "Consumidor Final"
            )
            items.append(
                AgingDocumentItem(
                    document_id=sale.id_sale,
                    document_number=sale.sale_number,
                    partner_id=sale.customer_id,
                    partner_name=cust_name,
                    issue_date=issue_dt,
                    due_date=due_dt,
                    pending_amount=pending,
                )
            )

        return FinancialAgingSelector.compute_aging(
            items,
            cutoff_date=cutoff_date,
            partner_label="Consumidor Final",
        )

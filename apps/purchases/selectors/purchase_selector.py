from django.db.models import Prefetch, Q, QuerySet
from django.shortcuts import get_object_or_404

from apps.core.selectors.base_selector import BaseSelector
from apps.purchases.models import Purchase


class PurchaseSelector(BaseSelector[Purchase]):
    """
    Selector encargado de las consultas relacionadas
    con las compras.

    Los selectors contienen exclusivamente lógica de lectura.
    """

    def __init__(self):
        super().__init__(Purchase)

    def get_queryset(
        self,
        include_deleted: bool = False,
        company_id: int | None = None,
    ) -> QuerySet[Purchase]:
        """
        Retorna el queryset base de compras optimizando
        las relaciones necesarias (proveedor, líneas de detalle y facturas asociadas).
        """
        from apps.invoices.models import Invoice

        invoice_qs = (
            Invoice.all_objects.all()
            if include_deleted
            else Invoice.objects.filter(is_active=True).only(
                "id",
                "invoice_number",
                "status",
                "document_type",
                "purchase_id",
                "is_active",
            )
        )

        return (
            super()
            .get_queryset(include_deleted=include_deleted, company_id=company_id)
            .select_related("supplier")
            .prefetch_related(
                "details",
                "details__product",
                Prefetch(
                    "invoices",
                    queryset=invoice_qs,
                    to_attr="prefetched_invoices",
                ),
            )
            .order_by("-id_purchase")
        )

    @staticmethod
    def get_purchase_payment_filter(
        purchase_id: int,
        company_id: int | None = None,
    ) -> Q:
        """
        Retorna la condición Q para identificar pagos asociados a una compra,
        utilizando la ForeignKey relacional 'purchase_id' y manteniendo compatibilidad
        con referencias de texto históricas acotadas estrictamente a la empresa.
        """
        base = f"COMPRA #{purchase_id}"
        legacy_ref_q = (
            Q(reference=base)
            | Q(reference__startswith=f"{base} -")
            | Q(reference__startswith=f"{base} ")
            | Q(reference__startswith=f"{base}:")
        )
        if company_id is not None:
            legacy_q = (
                Q(purchase__isnull=True)
                & legacy_ref_q
                & (
                    Q(cash_movements__cash_session__company_id=company_id)
                    | (
                        Q(cash_movements__isnull=True)
                        & (Q(sale__isnull=True) | Q(sale__company_id=company_id))
                    )
                )
            )
            return (
                Q(purchase_id=purchase_id, purchase__company_id=company_id) | legacy_q
            )
        return Q(purchase_id=purchase_id) | legacy_ref_q

    @staticmethod
    def get_purchase_paid_total(
        purchase_id: int,
        company_id: int | None = None,
    ):
        """
        Calcula el total efectivamente pagado (pagos completados y activos)
        de una compra, respetando el filtro estricto y aislamiento por empresa.
        """
        from decimal import Decimal

        from django.db.models import Sum

        from apps.cash.models.payment import Payment

        return Payment.objects.filter(
            PurchaseSelector.get_purchase_payment_filter(
                purchase_id,
                company_id=company_id,
            ),
            status=Payment.PaymentStatus.COMPLETED,
            is_active=True,
        ).aggregate(total=Sum("amount"))["total"] or Decimal("0.00")

    @staticmethod
    def attach_payment_totals(purchases) -> None:
        """
        Pre-calcula y asocia los totales pagados a una lista de compras en una única consulta,
        utilizando la relación directa purchase_id o la referencia histórica aislada por empresa,
        eliminando el problema de consultas N+1 en serializadores de compra.
        """
        import re
        from collections import defaultdict
        from decimal import Decimal

        from apps.cash.models.payment import Payment

        pur_list = list(purchases)
        if not pur_list:
            return

        pur_by_id = {
            p.id_purchase: getattr(p, "company_id", None)
            for p in pur_list
            if p and hasattr(p, "id_purchase")
        }
        pur_ids = set(pur_by_id.keys())
        if not pur_ids:
            return

        company_ids = {cid for cid in pur_by_id.values() if cid is not None}
        legacy_filter = Q(purchase__isnull=True) & Q(reference__startswith="COMPRA #")
        if company_ids:
            legacy_filter &= Q(
                cash_movements__cash_session__company_id__in=company_ids
            ) | (
                Q(cash_movements__isnull=True)
                & (Q(sale__isnull=True) | Q(sale__company_id__in=company_ids))
            )

        payments_by_pur = defaultdict(Decimal)
        purchase_ref_re = re.compile(r"^COMPRA #(\d+)(?:\D|$)")

        payments = (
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

        seen_payments = set()
        for p in payments:
            pay_pk = p.get("id_payment")
            if pay_pk in seen_payments:
                continue
            seen_payments.add(pay_pk)

            pid = p.get("purchase_id")
            if pid and pid in pur_ids:
                payments_by_pur[pid] += p["amount"]
            else:
                ref = p.get("reference") or ""
                m = purchase_ref_re.match(ref)
                if m:
                    legacy_pid = int(m.group(1))
                    if legacy_pid in pur_ids:
                        expected_cid = pur_by_id.get(legacy_pid)
                        pay_cid = p.get("cash_movements__cash_session__company_id")
                        sale_cid = p.get("sale__company_id")
                        if expected_cid is None or (
                            pay_cid in (None, expected_cid)
                            and sale_cid in (None, expected_cid)
                        ):
                            payments_by_pur[legacy_pid] += p["amount"]

        for p in pur_list:
            p._cached_paid = payments_by_pur.get(p.id_purchase, Decimal("0.00"))

    @staticmethod
    def get_purchases(company_id: int | None = None) -> QuerySet[Purchase]:
        """
        Retorna todas las compras.
        """
        return PurchaseSelector().get_all(company_id=company_id)

    @staticmethod
    def get_active_purchases(company_id: int | None = None) -> QuerySet[Purchase]:
        """
        Retorna únicamente las compras activas.
        """
        return PurchaseSelector().get_active(company_id=company_id)

    @staticmethod
    def get_purchase_by_id(
        purchase_id: int,
        include_deleted: bool = False,
        company_id: int | None = None,
    ) -> Purchase:
        """
        Obtiene una compra por su identificador con aislamiento tenant opcional.
        """
        return get_object_or_404(
            PurchaseSelector().get_queryset(
                include_deleted=include_deleted,
                company_id=company_id,
            ),
            pk=purchase_id,
        )

    @staticmethod
    def get_by_invoice_number(
        invoice_number: str,
        company_id: int | None = None,
    ) -> Purchase:
        """
        Obtiene una compra mediante su número de factura.
        """
        return get_object_or_404(
            PurchaseSelector().get_queryset(company_id=company_id),
            invoices__invoice_number=invoice_number,
        )

    @staticmethod
    def purchase_exists(
        *,
        invoice_number: str | None = None,
        company_id: int | None = None,
    ) -> bool:
        """
        Verifica si existe una compra mediante su número de factura.
        """
        selector = PurchaseSelector()

        if invoice_number is not None:
            filters = {"invoices__invoice_number": invoice_number}
            if company_id is not None:
                filters["company_id"] = company_id
            return selector.exists(**filters)

        return False

    @staticmethod
    def filter_purchases(
        *,
        supplier_id: int | None = None,
        status: str | None = None,
        invoice_number: str | None = None,
        is_active: bool | None = None,
        company_id: int | None = None,
    ) -> QuerySet[Purchase]:
        """
        Retorna compras aplicando filtros opcionales.
        """
        queryset = PurchaseSelector().get_queryset(company_id=company_id)

        if supplier_id is not None:
            queryset = queryset.filter(
                supplier_id=supplier_id,
            )

        if status:
            queryset = queryset.filter(
                status=status,
            )

        if invoice_number:
            queryset = queryset.filter(
                invoices__invoice_number__icontains=invoice_number,
            )

        if is_active is not None:
            queryset = queryset.filter(
                is_active=is_active,
            )

        return queryset.order_by("-created_at")

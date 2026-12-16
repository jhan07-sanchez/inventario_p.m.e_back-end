from __future__ import annotations

from django.core.cache import cache
from django.db.models import F

from apps.core.security.services.permission_service import PermissionService
from apps.core.tenant import extract_company_id
from apps.core.utils.transactions import run_post_commit


class SidebarCountersService:
    """
    Servicio de contadores dinámicos para badges del sidebar.

    Principios:
    - Caché estrictamente aislada por empresa (`sidebar_counters_company_{company_id}`).
    - TTL de 60 segundos.
    - Invalidación segura mediante `transaction.on_commit` (`run_post_commit`).
    - Nunca filtra métricas de módulos a los que el usuario no tiene acceso.
    """

    CACHE_KEY_PREFIX = "sidebar_counters_company"
    TTL_SECONDS = 60

    @classmethod
    def _build_cache_key(cls, company_id: int) -> str:
        return f"{cls.CACHE_KEY_PREFIX}_{company_id}"

    @classmethod
    def invalidate_company(cls, company_id: int | None) -> None:
        cid = extract_company_id(company_id)
        if cid is None:
            return
        cache_key = cls._build_cache_key(cid)
        run_post_commit(lambda: cache.delete(cache_key))

    @classmethod
    def get_company_counters(cls, company_id: int) -> dict[str, int]:
        cid = extract_company_id(company_id)
        if cid is None:
            return cls._empty_counters()

        cache_key = cls._build_cache_key(cid)
        cached = cache.get(cache_key)
        if isinstance(cached, dict):
            return dict(cached)

        from apps.inventory.models import Inventory
        from apps.purchases.models import Purchase
        from apps.purchases.selectors.purchase_payable_selector import (
            PurchasePayableSelector,
        )
        from apps.sales.selectors.sale_selector import SaleSelector

        # 1. Cartera pendiente (cuentas por cobrar con saldo > 0)
        pending_receivables = (
            SaleSelector.get_receivables_queryset(company_id=cid)
            .filter(paid_amount__lt=F("effective_total"))
            .count()
        )

        # 2. Cuentas por pagar pendientes
        pending_payables = PurchasePayableSelector.get_payables_queryset(
            company_id=cid,
            pending_only=True,
        ).count()

        # 3. Compras pendientes de recibir
        pending_purchases_receive = Purchase.objects.filter(
            company_id=cid,
            is_active=True,
            status=Purchase.Status.PENDING,
        ).count()

        # 4. Productos con stock bajo o agotado
        low_stock_products = Inventory.objects.filter(
            is_active=True,
            product__is_active=True,
            product__company_id=cid,
            current_stock__lte=F("minimum_stock"),
        ).count()

        # 5. Facturas / documentos vencidos (CxC + CxP con fecha vencimiento < hoy)
        overdue_receivables = SaleSelector.get_receivables_queryset(
            company_id=cid,
            overdue=True,
        ).count()
        overdue_payables = PurchasePayableSelector.get_payables_queryset(
            company_id=cid,
            overdue=True,
        ).count()
        overdue_invoices = overdue_receivables + overdue_payables

        counters = {
            "pending_receivables": int(pending_receivables),
            "pending_payables": int(pending_payables),
            "pending_purchases_receive": int(pending_purchases_receive),
            "low_stock_products": int(low_stock_products),
            "overdue_invoices": int(overdue_invoices),
            "overdue_receivables": int(overdue_receivables),
            "overdue_payables": int(overdue_payables),
        }
        cache.set(cache_key, counters, timeout=cls.TTL_SECONDS)
        return dict(counters)

    @classmethod
    def get_authorized_counters(cls, user, company_id: int) -> dict[str, int]:
        raw = cls.get_company_counters(company_id)
        if getattr(user, "is_superuser", False):
            return raw

        has_sales = PermissionService.user_has_permission(
            user, "sales.view", company_id=company_id
        )
        has_finance = PermissionService.user_has_permission(
            user, "finance.view", company_id=company_id
        )
        has_purchases = PermissionService.user_has_permission(
            user, "purchases.view", company_id=company_id
        )
        has_inventory = PermissionService.user_has_permission(
            user, "inventory.view", company_id=company_id
        )
        has_invoices = PermissionService.user_has_permission(
            user, "invoices.view", company_id=company_id
        )

        can_receivables = has_sales or has_finance
        can_payables = has_purchases or has_finance

        overdue_rec = raw["overdue_receivables"] if (can_receivables or has_invoices) else 0
        overdue_pay = raw["overdue_payables"] if (can_payables or has_invoices) else 0

        return {
            "pending_receivables": raw["pending_receivables"] if can_receivables else 0,
            "pending_payables": raw["pending_payables"] if can_payables else 0,
            "pending_purchases_receive": (
                raw["pending_purchases_receive"] if has_purchases else 0
            ),
            "low_stock_products": raw["low_stock_products"] if has_inventory else 0,
            "overdue_invoices": overdue_rec + overdue_pay,
            "overdue_receivables": overdue_rec,
            "overdue_payables": overdue_pay,
        }

    @staticmethod
    def _empty_counters() -> dict[str, int]:
        return {
            "pending_receivables": 0,
            "pending_payables": 0,
            "pending_purchases_receive": 0,
            "low_stock_products": 0,
            "overdue_invoices": 0,
            "overdue_receivables": 0,
            "overdue_payables": 0,
        }

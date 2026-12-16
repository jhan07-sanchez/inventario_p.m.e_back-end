from __future__ import annotations

from datetime import date
from decimal import Decimal

from django.db.models import Q, QuerySet
from django.shortcuts import get_object_or_404

from apps.core.selectors.base_selector import BaseSelector
from apps.inventory.models import Inventory
from apps.inventory.models.inventory_movement import InventoryMovement


class InventoryMovementSelector(BaseSelector[InventoryMovement]):
    """
    Selector encargado de las consultas relacionadas con los movimientos
    de inventario y el Kardex histórico por producto.
    """

    def __init__(self):
        super().__init__(InventoryMovement)

    def get_queryset(
        self,
        include_deleted: bool = False,
        company_id: int | None = None,
    ) -> QuerySet[InventoryMovement]:
        """
        Retorna el queryset base optimizando relaciones y resolviendo empates
        temporales con criterio estable (`id_movement`).
        """
        return (
            super()
            .get_queryset(include_deleted=include_deleted, company_id=company_id)
            .select_related("inventory", "inventory__product", "supplier", "user")
            .order_by("-created_at", "-id_movement")
        )

    @staticmethod
    def get_movements_by_inventory(id_inventory: int) -> QuerySet[InventoryMovement]:
        return (
            InventoryMovementSelector()
            .get_queryset()
            .filter(inventory_id=id_inventory)
        )

    @staticmethod
    def get_by_id(id_movement: int) -> InventoryMovement:
        return get_object_or_404(
            InventoryMovementSelector().get_queryset(),
            id_movement=id_movement,
        )

    @staticmethod
    def filter_movements(
        *,
        company_id: int | None = None,
        product_id: int | None = None,
        inventory: int | None = None,
        movement_type: str | None = None,
        origin_document: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        search: str | None = None,
        chronological: bool = False,
    ) -> QuerySet[InventoryMovement]:
        """
        Retorna movimientos aplicando filtros de Kardex confinados por empresa.
        """
        queryset = InventoryMovementSelector().get_queryset(company_id=company_id)

        if product_id is not None:
            queryset = queryset.filter(inventory__product_id=product_id)

        if inventory is not None:
            queryset = queryset.filter(inventory_id=inventory)

        if movement_type:
            queryset = queryset.filter(movement_type=movement_type.strip().upper())

        if date_from is not None:
            queryset = queryset.filter(created_at__date__gte=date_from)

        if date_to is not None:
            queryset = queryset.filter(created_at__date__lte=date_to)

        if origin_document:
            q_doc = origin_document.strip()
            if q_doc:
                queryset = queryset.filter(
                    Q(reference__icontains=q_doc) | Q(notes__icontains=q_doc)
                )

        if search:
            q = search.strip()
            if q:
                queryset = queryset.filter(
                    Q(inventory__product__code__icontains=q)
                    | Q(inventory__product__name__icontains=q)
                    | Q(inventory__product__barcode__icontains=q)
                    | Q(reference__icontains=q)
                    | Q(notes__icontains=q)
                )

        if chronological:
            return queryset.order_by("created_at", "id_movement")
        return queryset.order_by("-created_at", "-id_movement")

    @staticmethod
    def infer_origin_type(reference: str | None, notes: str | None = None) -> str:
        text = f"{reference or ''} {notes or ''}".upper()
        if "COMPRA" in text or "PURCHASE" in text:
            return "PURCHASE"
        if "VENTA" in text or "SALE" in text:
            return "SALE"
        if "NOTA CR" in text or "CREDIT_NOTE" in text or "NC-" in text:
            return "CREDIT_NOTE"
        if "DEVOLUC" in text or "RETURN" in text:
            return "RETURN"
        if "AJUSTE" in text or "ADJ" in text:
            return "ADJUSTMENT"
        return "MANUAL"

    @classmethod
    def attach_kardex_metadata(cls, movements) -> list[InventoryMovement]:
        """
        Adjunta a cada movimiento `signed_quantity`, `running_balance` y `origin_type`
        sin ejecutar consultas adicionales.
        """
        mov_list = list(movements)
        for m in mov_list:
            if m.movement_type == InventoryMovement.MovementType.ENTRY:
                signed = m.quantity
            elif m.movement_type == InventoryMovement.MovementType.EXIT:
                signed = -m.quantity
            else:
                signed = m.new_stock - m.previous_stock

            m._cached_kardex_info = {
                "signed_quantity": signed,
                "running_balance": m.new_stock,
                "origin_type": cls.infer_origin_type(m.reference, m.notes),
                "description": (m.notes or m.reference or "").strip(),
            }
        return mov_list

    @classmethod
    def get_kardex_summary(
        cls,
        *,
        company_id: int | None,
        product_id: int | None = None,
        inventory_id: int | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        movement_type: str | None = None,
        origin_document: str | None = None,
        search: str | None = None,
    ) -> dict:
        """
        Calcula saldo inicial, total de entradas, total de salidas y saldo final
        para el Kardex filtrado (sin inventar movimientos históricos).
        """
        if company_id is None:
            return {
                "has_product_scope": False,
                "initial_balance": "0.00",
                "total_entries": "0.00",
                "total_exits": "0.00",
                "final_balance": "0.00",
                "movements_count": 0,
            }

        qs = cls.filter_movements(
            company_id=company_id,
            product_id=product_id,
            inventory=inventory_id,
            movement_type=movement_type,
            origin_document=origin_document,
            date_from=date_from,
            date_to=date_to,
            search=search,
            chronological=True,
        )
        rows = list(qs)

        total_entries = Decimal("0.00")
        total_exits = Decimal("0.00")
        for m in rows:
            if m.movement_type == InventoryMovement.MovementType.ENTRY:
                total_entries += m.quantity
            elif m.movement_type == InventoryMovement.MovementType.EXIT:
                total_exits += m.quantity
            else:
                delta = m.new_stock - m.previous_stock
                if delta >= Decimal("0.00"):
                    total_entries += delta
                else:
                    total_exits += abs(delta)

        has_product_scope = product_id is not None or inventory_id is not None
        initial_balance = Decimal("0.00")
        final_balance = total_entries - total_exits

        if has_product_scope:
            inv_qs = Inventory.objects.filter(
                product__company_id=company_id,
                is_active=True,
            ).select_related("product")
            if product_id is not None:
                inv_qs = inv_qs.filter(product_id=product_id)
            if inventory_id is not None:
                inv_qs = inv_qs.filter(pk=inventory_id)
            inv = inv_qs.first()

            # Saldo inicial real: último movimiento previo a date_from si existe
            prior_qs = cls.filter_movements(
                company_id=company_id,
                product_id=product_id,
                inventory=inventory_id,
                chronological=False,
            )
            if date_from is not None:
                prior = prior_qs.filter(created_at__date__lt=date_from).first()
                if prior is not None:
                    initial_balance = prior.new_stock
                elif rows:
                    initial_balance = rows[0].previous_stock
                else:
                    after = (
                        prior_qs.filter(created_at__date__gte=date_from)
                        .order_by("created_at", "id_movement")
                        .first()
                    )
                    if after is not None:
                        initial_balance = after.previous_stock
                    elif inv is not None:
                        initial_balance = inv.current_stock
            else:
                if rows:
                    initial_balance = rows[0].previous_stock
                elif inv is not None:
                    initial_balance = inv.current_stock

            if rows and not movement_type and not origin_document and not search:
                final_balance = rows[-1].new_stock
            else:
                final_balance = initial_balance + total_entries - total_exits

        return {
            "has_product_scope": has_product_scope,
            "initial_balance": str(initial_balance),
            "total_entries": str(total_entries),
            "total_exits": str(total_exits),
            "final_balance": str(final_balance),
            "movements_count": len(rows),
        }

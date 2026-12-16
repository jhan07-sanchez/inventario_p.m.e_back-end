from datetime import date

from rest_framework import status
from rest_framework.filters import OrderingFilter, SearchFilter

from apps.core.helpers.boolean_parser import parse_bool
from apps.core.security import HasPermission
from apps.core.views.base_viewset import BaseGenericViewSet
from apps.inventory.docs.movement_docs import (
    movement_detail_schema,
    movement_list_schema,
)
from apps.inventory.models.inventory_movement import InventoryMovement
from apps.inventory.selectors.inventory_movement_selector import (
    InventoryMovementSelector,
)
from apps.inventory.serializers.inventory_serializer import (
    InventoryMovementDetailSerializer,
    InventoryMovementListSerializer,
)
from apps.users.permissions import IsAuthenticatedAndActive


class InventoryMovementViewSet(BaseGenericViewSet):
    """
    ViewSet encargado de consultar el Kardex e historial
    global de movimientos de inventario.
    Solo lectura.
    """

    http_method_names = ["get", "head", "options"]
    queryset = InventoryMovement.objects.none()

    permission_classes = [IsAuthenticatedAndActive]
    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = [
        "inventory__product__code",
        "inventory__product__name",
        "inventory__product__barcode",
        "reference",
    ]
    ordering_fields = [
        "created_at",
        "id_movement",
        "movement_type",
        "quantity",
        "previous_stock",
        "new_stock",
        "reference",
        "inventory__product__code",
    ]

    def get_permissions(self):
        """
        Retorna los permisos requeridos según la acción.
        """

        permission_map = {
            "list": (
                IsAuthenticatedAndActive,
                HasPermission("inventory.view"),
            ),
            "retrieve": (
                IsAuthenticatedAndActive,
                HasPermission("inventory.view"),
            ),
        }

        classes = permission_map.get(
            self.action,
            (
                IsAuthenticatedAndActive,
                HasPermission("inventory.view"),
            ),
        )

        return [permission() for permission in classes]

    @staticmethod
    def _parse_int(raw_val: str | None) -> int | None:
        if not raw_val or not str(raw_val).strip():
            return None
        try:
            return int(str(raw_val).strip())
        except (TypeError, ValueError):
            return -1

    @staticmethod
    def _parse_date(raw_val: str | None) -> date | None:
        if not raw_val or not str(raw_val).strip():
            return None
        try:
            return date.fromisoformat(str(raw_val).strip())
        except ValueError:
            return None

    def _extract_kardex_filters(self) -> dict:
        qp = self.request.query_params
        chronological = parse_bool(qp.get("chronological"))
        if chronological is None:
            ordering = (qp.get("ordering") or "").strip()
            chronological = ordering in ("created_at", "id_movement")

        return {
            "company_id": self.get_company_id(self.request),
            "product_id": self._parse_int(qp.get("product_id") or qp.get("product")),
            "inventory_id": self._parse_int(qp.get("inventory_id") or qp.get("inventory")),
            "movement_type": qp.get("movement_type"),
            "origin_document": qp.get("origin_document"),
            "date_from": self._parse_date(qp.get("date_from") or qp.get("start_date")),
            "date_to": self._parse_date(qp.get("date_to") or qp.get("end_date")),
            "chronological": bool(chronological),
        }

    def get_queryset(self):
        """
        Retorna el queryset global de movimientos de inventario aislado por tenant
        con filtros de Kardex.
        """
        filters = self._extract_kardex_filters()
        qs = InventoryMovementSelector.filter_movements(
            company_id=filters["company_id"],
            product_id=filters["product_id"],
            inventory=filters["inventory_id"],
            movement_type=filters["movement_type"],
            origin_document=filters["origin_document"],
            date_from=filters["date_from"],
            date_to=filters["date_to"],
            chronological=filters["chronological"],
        )
        return self.isolate_queryset(qs)

    def get_serializer_class(self):
        """
        Retorna el serializer correspondiente.
        """
        if self.action == "list":
            return InventoryMovementListSerializer

        return InventoryMovementDetailSerializer

    @movement_list_schema
    def list(self, request, *args, **kwargs):
        """
        Lista movimientos de inventario / Kardex con filtros, orden cronológico estable y resumen.
        """
        filters = self._extract_kardex_filters()
        queryset = self.filter_queryset(self.get_queryset())
        summary = InventoryMovementSelector.get_kardex_summary(
            company_id=filters["company_id"],
            product_id=filters["product_id"],
            inventory_id=filters["inventory_id"],
            date_from=filters["date_from"],
            date_to=filters["date_to"],
            movement_type=filters["movement_type"],
            origin_document=filters["origin_document"],
            search=request.query_params.get("search"),
        )

        page = self.paginate_queryset(queryset)

        if page is not None:
            InventoryMovementSelector.attach_kardex_metadata(page)
            serializer = self.get_serializer(page, many=True)
            paginated = self.get_paginated_response(serializer.data)
            if isinstance(paginated.data, dict) and isinstance(
                paginated.data.get("data"), dict
            ):
                paginated.data["data"]["summary"] = summary
            return paginated

        rows = InventoryMovementSelector.attach_kardex_metadata(queryset)
        serializer = self.get_serializer(rows, many=True)
        return self.success_response(
            message="Movimientos obtenidos correctamente.",
            code="MOVEMENTS_FETCHED",
            data=serializer.data,
            status_code=status.HTTP_200_OK,
        )

    @movement_detail_schema
    def retrieve(self, request, *args, **kwargs):
        """
        Obtiene el detalle de un movimiento garantizando aislamiento tenant.
        """
        movement = self.get_object()
        InventoryMovementSelector.attach_kardex_metadata([movement])
        serializer = self.get_serializer(movement)

        return self.success_response(
            message="Movimiento obtenido correctamente.",
            code="MOVEMENT_FETCHED",
            data=serializer.data,
            status_code=status.HTTP_200_OK,
        )

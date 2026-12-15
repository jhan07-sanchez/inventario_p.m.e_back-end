from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.filters import OrderingFilter, SearchFilter

from apps.core.security import HasPermission
from apps.core.views.base_viewset import BaseViewSet
from apps.purchases.docs.purchase_docs import (
    purchase_cancel_schema,
    purchase_complete_schema,
    purchase_confirm_schema,
    purchase_create_schema,
    purchase_delete_schema,
    purchase_detail_schema,
    purchase_list_schema,
    purchase_partial_update_schema,
    purchase_pay_schema,
    purchase_payments_schema,
    purchase_receive_schema,
    purchase_restore_schema,
    purchase_update_schema,
)
from apps.purchases.models import Purchase
from apps.purchases.selectors.purchase_selector import PurchaseSelector
from apps.purchases.serializers.purchase_serializer import (
    PurchaseCreateSerializer,
    PurchaseListSerializer,
    PurchasePaySerializer,
    PurchaseRetrieveSerializer,
    PurchaseUpdateSerializer,
)
from apps.purchases.services.purchase_payment_service import PurchasePaymentService
from apps.purchases.services.purchase_service import PurchaseService
from apps.users.permissions import IsAuthenticatedAndActive


class PurchaseViewSet(BaseViewSet):
    """
    ViewSet encargado de administrar las compras
    del sistema.
    """

    queryset = Purchase.objects.all()

    permission_classes = [IsAuthenticatedAndActive]
    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = [
        "notes",
        "supplier__business_name",
        "supplier__first_name",
        "supplier__last_name",
        "supplier__document_number",
    ]

    def get_permissions(self):
        """
        Retorna los permisos requeridos según la acción.
        """

        permission_map = {
            "list": (
                IsAuthenticatedAndActive,
                HasPermission("purchases.view"),
            ),
            "retrieve": (
                IsAuthenticatedAndActive,
                HasPermission("purchases.view"),
            ),
            "create": (
                IsAuthenticatedAndActive,
                HasPermission("purchases.create"),
            ),
            "update": (
                IsAuthenticatedAndActive,
                HasPermission("purchases.update"),
            ),
            "partial_update": (
                IsAuthenticatedAndActive,
                HasPermission("purchases.update"),
            ),
            "destroy": (
                IsAuthenticatedAndActive,
                HasPermission("purchases.delete"),
            ),
            "confirm": (
                IsAuthenticatedAndActive,
                HasPermission("purchases.update"),
            ),
            "receive": (
                IsAuthenticatedAndActive,
                HasPermission("purchases.update"),
            ),
            "complete": (
                IsAuthenticatedAndActive,
                HasPermission("purchases.update"),
            ),
            "cancel": (
                IsAuthenticatedAndActive,
                HasPermission("purchases.update"),
            ),
            "restore": (
                IsAuthenticatedAndActive,
                HasPermission("purchases.update"),
            ),
            "pay": (
                IsAuthenticatedAndActive,
                HasPermission("purchases.update"),
            ),
            "payments": (
                IsAuthenticatedAndActive,
                HasPermission("purchases.view"),
            ),
        }

        classes = permission_map.get(
            self.action,
            (
                IsAuthenticatedAndActive,
                HasPermission("purchases.view"),
            ),
        )

        return [permission() for permission in classes]

    def get_queryset(self):
        """
        Retorna el queryset de compras.

        Las consultas son delegadas al PurchaseSelector y aisladas por tenant.
        """

        company_id = self.get_company_id(self.request)
        qs = PurchaseSelector.get_purchases(company_id=company_id)
        return self.isolate_queryset(qs)

    def get_serializer_class(self):
        """
        Retorna el serializer correspondiente
        según la acción ejecutada.
        """

        if self.action == "list":
            return PurchaseListSerializer

        if self.action == "retrieve":
            return PurchaseRetrieveSerializer

        if self.action == "create":
            return PurchaseCreateSerializer

        if self.action == "pay":
            return PurchasePaySerializer

        if self.action in (
            "update",
            "partial_update",
        ):
            return PurchaseUpdateSerializer

        return PurchaseRetrieveSerializer

    @purchase_list_schema
    def list(self, request, *args, **kwargs):
        """
        Lista todas las compras.
        """

        queryset = self.filter_queryset(
            self.get_queryset(),
        )

        page = self.paginate_queryset(
            queryset,
        )

        if page is not None:
            PurchaseSelector.attach_payment_totals(page)
            serializer = self.get_serializer(
                page,
                many=True,
            )

            return self.get_paginated_response(
                serializer.data,
            )

        PurchaseSelector.attach_payment_totals(queryset)
        serializer = self.get_serializer(
            queryset,
            many=True,
        )

        return self.success_response(
            message="Compras obtenidas correctamente.",
            code="PURCHASES_FETCHED",
            data=serializer.data,
            status_code=status.HTTP_200_OK,
        )

    @purchase_detail_schema
    def retrieve(self, request, *args, **kwargs):
        """
        Obtiene el detalle de una compra garantizando aislamiento tenant.
        """

        purchase = self.get_object()

        serializer = self.get_serializer(
            purchase,
        )

        return self.success_response(
            message="Compra obtenida correctamente.",
            code="PURCHASE_FETCHED",
            data=serializer.data,
            status_code=status.HTTP_200_OK,
        )

    @purchase_create_schema
    def create(self, request, *args, **kwargs):
        """
        Crea una nueva compra asociándola a la empresa activa.
        """

        def _execute():
            serializer = self.get_serializer(
                data=request.data,
            )

            serializer.is_valid(
                raise_exception=True,
            )

            try:
                company_id = self.get_company_id(request)
                if company_id is None and not getattr(
                    request.user, "is_superuser", False
                ):
                    return self.error_response(
                        message="Se requiere una empresa activa para crear compras.",
                        code="COMPANY_REQUIRED",
                        status_code=status.HTTP_400_BAD_REQUEST,
                    )
                purchase = PurchaseService.create_purchase(
                    serializer.to_dto(company_id=company_id),
                )

                response_serializer = PurchaseRetrieveSerializer(
                    purchase,
                )

                return self.success_response(
                    message="Compra creada correctamente.",
                    code="PURCHASE_CREATED",
                    data=response_serializer.data,
                    status_code=status.HTTP_201_CREATED,
                )

            except ValidationError as exception:
                return self.handle_validation_error(
                    exception,
                    message="No fue posible crear la compra.",
                )

        return self.run_idempotent(request, "purchases.create", _execute)

    @purchase_update_schema
    def update(self, request, *args, **kwargs):
        """
        Actualiza completamente una compra garantizando aislamiento tenant.
        """

        purchase = self.get_object()

        serializer = self.get_serializer(
            purchase,
            data=request.data,
        )

        serializer.is_valid(
            raise_exception=True,
        )

        try:
            purchase = PurchaseService.update_purchase(
                purchase,
                serializer.to_dto(),
            )

            response_serializer = PurchaseRetrieveSerializer(
                purchase,
            )

            return self.success_response(
                message="Compra actualizada correctamente.",
                code="PURCHASE_UPDATED",
                data=response_serializer.data,
                status_code=status.HTTP_200_OK,
            )

        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible actualizar la compra.",
            )

    @purchase_partial_update_schema
    def partial_update(self, request, *args, **kwargs):
        """
        Actualiza parcialmente una compra garantizando aislamiento tenant.
        """

        purchase = self.get_object()

        serializer = self.get_serializer(
            purchase,
            data=request.data,
            partial=True,
        )

        serializer.is_valid(
            raise_exception=True,
        )

        try:
            purchase = PurchaseService.update_purchase(
                purchase,
                serializer.to_dto(),
            )

            response_serializer = PurchaseRetrieveSerializer(
                purchase,
            )

            return self.success_response(
                message="Compra actualizada parcialmente.",
                code="PURCHASE_PARTIAL_UPDATED",
                data=response_serializer.data,
                status_code=status.HTTP_200_OK,
            )

        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible actualizar la compra.",
            )

    @purchase_delete_schema
    def destroy(self, request, *args, **kwargs):
        """
        Realiza el borrado lógico de una compra garantizando aislamiento tenant.
        """

        purchase = self.get_object()

        try:
            PurchaseService.deactivate_purchase(
                purchase,
            )

            return self.success_response(
                message="Compra desactivada correctamente.",
                code="PURCHASE_DELETED",
                status_code=status.HTTP_200_OK,
            )

        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible desactivar la compra.",
            )

    @purchase_restore_schema
    @action(
        detail=True,
        methods=["post"],
        url_path="restore",
    )
    def restore(self, request, pk=None):
        """
        Restaura una compra previamente desactivada garantizando aislamiento tenant.
        """

        qs = self.isolate_queryset(
            PurchaseSelector().get_queryset(include_deleted=True)
        )
        purchase = get_object_or_404(qs, id_purchase=pk)

        try:
            PurchaseService.restore_purchase(purchase)
            serializer = PurchaseRetrieveSerializer(purchase)

            return self.success_response(
                message="Compra restaurada correctamente.",
                code="PURCHASE_RESTORED",
                data=serializer.data,
                status_code=status.HTTP_200_OK,
            )
        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible restaurar la compra.",
            )

    @purchase_confirm_schema
    @action(
        detail=True,
        methods=["post"],
        url_path="confirm",
    )
    def confirm(self, request, pk=None):
        """
        Confirma una compra (DRAFT -> PENDING) con verificación tenant e idempotencia.
        """
        purchase = self.get_object()

        def _execute():
            try:
                confirmed = PurchaseService.confirm_purchase(purchase)
                serializer = PurchaseRetrieveSerializer(confirmed)

                return self.success_response(
                    message="Compra confirmada con éxito.",
                    code="PURCHASE_CONFIRMED",
                    data=serializer.data,
                    status_code=status.HTTP_200_OK,
                )
            except ValidationError as exception:
                return self.handle_validation_error(
                    exception,
                    message="No fue posible confirmar la compra.",
                )

        return self.run_idempotent(
            request, f"purchases.confirm.{purchase.pk}", _execute
        )

    @purchase_receive_schema
    @action(
        detail=True,
        methods=["post"],
        url_path="receive",
    )
    def receive(self, request, pk=None):
        """
        Recibe una compra e incrementa inventario (PENDING -> RECEIVED) con verificación tenant.
        """
        purchase = self.get_object()

        def _execute():
            try:
                received = PurchaseService.receive_purchase(purchase, user=request.user)
                serializer = PurchaseRetrieveSerializer(received)

                return self.success_response(
                    message="Compra recibida y stock actualizado con éxito.",
                    code="PURCHASE_RECEIVED",
                    data=serializer.data,
                    status_code=status.HTTP_200_OK,
                )
            except ValidationError as exception:
                return self.handle_validation_error(
                    exception,
                    message="No fue posible recibir la compra.",
                )

        return self.run_idempotent(
            request, f"purchases.receive.{purchase.pk}", _execute
        )

    @purchase_complete_schema
    @action(
        detail=True,
        methods=["post"],
        url_path="complete",
    )
    def complete(self, request, pk=None):
        """
        Completa una compra (RECEIVED -> COMPLETED) con verificación tenant.
        """
        purchase = self.get_object()

        def _execute():
            try:
                completed = PurchaseService.complete_purchase(purchase)
                serializer = PurchaseRetrieveSerializer(completed)

                return self.success_response(
                    message="Compra completada con éxito.",
                    code="PURCHASE_COMPLETED",
                    data=serializer.data,
                    status_code=status.HTTP_200_OK,
                )
            except ValidationError as exception:
                return self.handle_validation_error(
                    exception,
                    message="No fue posible completar la compra.",
                )

        return self.run_idempotent(
            request, f"purchases.complete.{purchase.pk}", _execute
        )

    @purchase_cancel_schema
    @action(
        detail=True,
        methods=["post"],
        url_path="cancel",
    )
    def cancel(self, request, pk=None):
        """
        Cancela una compra con verificación tenant.
        """
        purchase = self.get_object()

        def _execute():
            try:
                cancelled = PurchaseService.cancel_purchase(purchase)
                serializer = PurchaseRetrieveSerializer(cancelled)

                return self.success_response(
                    message="Compra cancelada con éxito.",
                    code="PURCHASE_CANCELLED",
                    data=serializer.data,
                    status_code=status.HTTP_200_OK,
                )
            except ValidationError as exception:
                return self.handle_validation_error(
                    exception,
                    message="No fue posible cancelar la compra.",
                )

        return self.run_idempotent(request, f"purchases.cancel.{purchase.pk}", _execute)

    @purchase_pay_schema
    @action(
        detail=True,
        methods=["post"],
        url_path="pay",
    )
    def pay(self, request, pk=None):
        """
        Registra el pago de una compra a proveedor, afectando la caja chica o banco.
        """
        purchase = self.get_object()

        def _execute():
            serializer = self.get_serializer(data=request.data)
            serializer.is_valid(raise_exception=True)

            try:
                company_id = self.get_company_id(request)
                result = PurchasePaymentService.pay_purchase(
                    purchase_id=purchase.pk,
                    dto=serializer.to_dto(),
                    user=request.user,
                    company_id=company_id,
                )
                return self.success_response(
                    message="Pago a proveedor registrado correctamente.",
                    code="PURCHASE_PAYMENT_REGISTERED",
                    data=result,
                    status_code=status.HTTP_201_CREATED,
                )
            except ValidationError as exception:
                return self.handle_validation_error(
                    exception,
                    message="Error al procesar el pago de la compra.",
                )

        return self.run_idempotent(request, f"purchases.pay.{purchase.pk}", _execute)

    @purchase_payments_schema
    @action(
        detail=True,
        methods=["get"],
        url_path="payments",
    )
    def payments(self, request, pk=None):
        """
        Obtiene el historial y estado consolidado de pagos de una compra.
        """
        purchase = self.get_object()
        company_id = self.get_company_id(request) or getattr(
            purchase, "company_id", None
        )
        summary = PurchasePaymentService.get_purchase_payment_summary(
            purchase.pk,
            company_id=company_id,
        )
        return self.success_response(
            message="Pagos de la compra obtenidos con éxito.",
            code="PURCHASE_PAYMENTS_FETCHED",
            data=summary,
            status_code=status.HTTP_200_OK,
        )

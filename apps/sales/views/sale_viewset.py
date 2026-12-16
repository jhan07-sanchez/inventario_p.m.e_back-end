from datetime import date

from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.filters import OrderingFilter, SearchFilter

from apps.core.helpers.boolean_parser import parse_bool
from apps.core.security import HasPermission
from apps.core.security.services.permission_service import PermissionService
from apps.core.views.base_viewset import BaseViewSet
from apps.sales.docs.sale_docs import (
    quick_sale_schema,
    sale_cancel_schema,
    sale_complete_schema,
    sale_create_schema,
    sale_delete_schema,
    sale_detail_schema,
    sale_list_schema,
    sale_partial_return_schema,
    sale_partial_update_schema,
    sale_pay_schema,
    sale_payment_reverse_schema,
    sale_payments_schema,
    sale_receivables_aging_schema,
    sale_receivables_schema,
    sale_restore_schema,
    sale_update_schema,
)
from apps.sales.models import Sale
from apps.sales.selectors.sale_selector import SaleSelector
from apps.sales.serializers.sale_serializer import (
    PartialReturnSerializer,
    SaleCancelSerializer,
    SaleCreateSerializer,
    SaleListSerializer,
    SalePaymentReverseSerializer,
    SalePaySerializer,
    SaleRetrieveSerializer,
    SaleUpdateSerializer,
)
from apps.sales.services.sale_payment_service import SalePaymentService
from apps.sales.services.sale_service import SaleService
from apps.users.permissions import IsAuthenticatedAndActive


class SaleViewSet(BaseViewSet):
    """
    ViewSet encargado de administrar las ventas del sistema.
    """

    queryset = Sale.objects.all()

    permission_classes = [IsAuthenticatedAndActive]
    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = [
        "sale_number",
        "notes",
        "customer__business_name",
        "customer__first_name",
        "customer__last_name",
        "customer__document_number",
    ]

    def get_permissions(self):
        """
        Retorna los permisos requeridos según la acción.
        """

        permission_map = {
            "list": (
                IsAuthenticatedAndActive,
                HasPermission("sales.view"),
            ),
            "retrieve": (
                IsAuthenticatedAndActive,
                HasPermission("sales.view"),
            ),
            "create": (
                IsAuthenticatedAndActive,
                HasPermission("sales.create"),
            ),
            "update": (
                IsAuthenticatedAndActive,
                HasPermission("sales.update"),
            ),
            "partial_update": (
                IsAuthenticatedAndActive,
                HasPermission("sales.update"),
            ),
            "destroy": (
                IsAuthenticatedAndActive,
                HasPermission("sales.delete"),
            ),
            "complete": (
                IsAuthenticatedAndActive,
                (
                    HasPermission("sales.complete")
                    | HasPermission("sales.approve")
                    | HasPermission("sales.update")
                )
                & (
                    HasPermission("sales.invoice")
                    | HasPermission("sales.approve")
                    | HasPermission("sales.update")
                ),
            ),
            "cancel": (
                IsAuthenticatedAndActive,
                (HasPermission("sales.cancel") | HasPermission("sales.update")),
            ),
            "restore": (
                IsAuthenticatedAndActive,
                HasPermission("sales.update"),
            ),
            "quick_sale": (
                IsAuthenticatedAndActive,
                HasPermission("sales.create"),
            ),
            "pay": (
                IsAuthenticatedAndActive,
                (
                    HasPermission("sales.update")
                    | HasPermission("cash.movement")
                    | HasPermission("sales.invoice")
                ),
            ),
            "payments": (
                IsAuthenticatedAndActive,
                HasPermission("sales.view"),
            ),
            "reverse_payment": (
                IsAuthenticatedAndActive,
                (HasPermission("sales.cancel") | HasPermission("finance.update")),
            ),
            "receivables": (
                IsAuthenticatedAndActive,
                (HasPermission("sales.view") | HasPermission("finance.view")),
            ),
            "receivables_aging": (
                IsAuthenticatedAndActive,
                (HasPermission("sales.view") | HasPermission("finance.view")),
            ),
            "partial_return": (
                IsAuthenticatedAndActive,
                (
                    HasPermission("sales.update")
                    | HasPermission("sales.cancel")
                    | HasPermission("invoices.create")
                ),
            ),
        }

        classes = permission_map.get(
            self.action,
            (
                IsAuthenticatedAndActive,
                HasPermission("sales.view"),
            ),
        )

        return [permission() for permission in classes]

    def get_queryset(self):
        """
        Retorna el queryset de ventas confinado al tenant activo con filtros server-side.
        """

        customer_id = self.request.query_params.get("customer_id")
        customer = self.request.query_params.get("customer")
        sale_number = self.request.query_params.get("sale_number")
        sale_type = self.request.query_params.get("sale_type")
        payment_method = self.request.query_params.get("payment_method")
        sale_status = self.request.query_params.get("status")
        invoice_number = self.request.query_params.get("invoice_number")
        invoice_status = self.request.query_params.get("invoice_status")
        sale_date = self.request.query_params.get(
            "date"
        ) or self.request.query_params.get("sale_date")
        subtotal = self.request.query_params.get("subtotal")
        total = self.request.query_params.get("total")
        company_id = self.get_company_id(self.request)

        parsed_is_active = parse_bool(self.request.query_params.get("is_active"))
        is_active = True if parsed_is_active is None else parsed_is_active

        qs = SaleSelector.filter_sales(
            customer_id=customer_id,
            customer=customer,
            sale_number=sale_number,
            sale_type=sale_type,
            payment_method=payment_method,
            status=sale_status,
            invoice_number=invoice_number,
            invoice_status=invoice_status,
            sale_date=sale_date,
            subtotal=subtotal,
            total=total,
            is_active=is_active,
            company_id=company_id,
        )
        return self.isolate_queryset(qs)

    def get_serializer_class(self):
        """
        Retorna el serializer correspondiente según la acción ejecutada.
        """

        if self.action in ("list", "receivables"):
            return SaleListSerializer

        if self.action == "retrieve":
            return SaleRetrieveSerializer

        if self.action == "create":
            return SaleCreateSerializer

        if self.action in ("update", "partial_update"):
            return SaleUpdateSerializer

        if self.action == "cancel":
            return SaleCancelSerializer

        if self.action == "pay":
            return SalePaySerializer

        if self.action == "reverse_payment":
            return SalePaymentReverseSerializer

        return SaleRetrieveSerializer

    @sale_list_schema
    def list(self, request, *args, **kwargs):
        """
        Lista todas las ventas.
        """

        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)

        if page is not None:
            SaleSelector.attach_payment_totals(page)
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)

        SaleSelector.attach_payment_totals(queryset)
        serializer = self.get_serializer(queryset, many=True)

        return self.success_response(
            message="Ventas obtenidas correctamente.",
            code="SALES_FETCHED",
            data=serializer.data,
            status_code=status.HTTP_200_OK,
        )

    @sale_detail_schema
    def retrieve(self, request, *args, **kwargs):
        """
        Obtiene el detalle de una venta garantizando aislamiento tenant.
        """

        sale = self.get_object()
        serializer = self.get_serializer(sale)

        return self.success_response(
            message="Venta obtenida correctamente.",
            code="SALE_FETCHED",
            data=serializer.data,
            status_code=status.HTTP_200_OK,
        )

    @sale_create_schema
    def create(self, request, *args, **kwargs):
        """
        Crea una nueva venta.
        """

        def _execute():
            serializer = self.get_serializer(data=request.data)
            serializer.is_valid(raise_exception=True)

            try:
                company_id = self.get_company_id(request)
                if company_id is None and not getattr(
                    request.user, "is_superuser", False
                ):
                    return self.error_response(
                        message="Se requiere una empresa activa para crear ventas.",
                        code="COMPANY_REQUIRED",
                        status_code=status.HTTP_400_BAD_REQUEST,
                    )
                sale = SaleService.create_sale(
                    serializer.to_dto(company_id=company_id),
                    request.user,
                )

                response_serializer = SaleRetrieveSerializer(sale)

                return self.success_response(
                    message="Venta creada correctamente.",
                    code="SALE_CREATED",
                    data=response_serializer.data,
                    status_code=status.HTTP_201_CREATED,
                )

            except ValidationError as exception:
                return self.handle_validation_error(
                    exception,
                    message="No fue posible crear la venta.",
                )

        return self.run_idempotent(request, "sales.create", _execute)

    @sale_update_schema
    def update(self, request, *args, **kwargs):
        """
        Actualiza completamente una venta garantizando aislamiento tenant.
        """

        sale = self.get_object()
        serializer = self.get_serializer(sale, data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            sale = SaleService.update_sale(sale, serializer.to_dto())
            response_serializer = SaleRetrieveSerializer(sale)

            return self.success_response(
                message="Venta actualizada correctamente.",
                code="SALE_UPDATED",
                data=response_serializer.data,
                status_code=status.HTTP_200_OK,
            )

        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible actualizar la venta.",
            )

    @sale_partial_update_schema
    def partial_update(self, request, *args, **kwargs):
        """
        Actualiza parcialmente una venta garantizando aislamiento tenant.
        """

        sale = self.get_object()
        serializer = self.get_serializer(
            sale,
            data=request.data,
            partial=True,
        )
        serializer.is_valid(raise_exception=True)

        try:
            sale = SaleService.update_sale(sale, serializer.to_dto())
            response_serializer = SaleRetrieveSerializer(sale)

            return self.success_response(
                message="Venta actualizada parcialmente.",
                code="SALE_PARTIAL_UPDATED",
                data=response_serializer.data,
                status_code=status.HTTP_200_OK,
            )

        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible actualizar la venta.",
            )

    @sale_delete_schema
    def destroy(self, request, *args, **kwargs):
        """
        Realiza el borrado lógico de una venta.
        """

        sale = self.get_object()

        try:
            SaleService.deactivate_sale(sale)

            return self.success_response(
                message="Venta desactivada correctamente.",
                code="SALE_DELETED",
                status_code=status.HTTP_200_OK,
            )

        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible desactivar la venta.",
            )

    @sale_restore_schema
    @action(
        detail=True,
        methods=["post"],
        url_path="restore",
    )
    def restore(self, request, pk=None):
        """
        Restaura una venta previamente desactivada.
        """

        qs = self.isolate_queryset(SaleSelector().get_queryset(include_deleted=True))
        sale = get_object_or_404(qs, id_sale=pk)

        try:
            SaleService.restore_sale(sale)
            serializer = SaleRetrieveSerializer(sale)

            return self.success_response(
                message="Venta restaurada correctamente.",
                code="SALE_RESTORED",
                data=serializer.data,
                status_code=status.HTTP_200_OK,
            )
        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible restaurar la venta.",
            )

    @sale_complete_schema
    @action(
        detail=True,
        methods=["post"],
        url_path="complete",
    )
    def complete(self, request, pk=None):
        """
        Completa una venta y descuenta el inventario.
        """

        sale = self.get_object()

        def _execute():
            try:
                completed = SaleService.complete_sale(sale, request.user)
                serializer = SaleRetrieveSerializer(completed)

                return self.success_response(
                    message="Venta completada y stock actualizado con éxito.",
                    code="SALE_COMPLETED",
                    data=serializer.data,
                    status_code=status.HTTP_200_OK,
                )

            except ValidationError as exception:
                return self.handle_validation_error(
                    exception,
                    message="No fue posible completar la venta.",
                )

        return self.run_idempotent(request, f"sales.complete.{sale.pk}", _execute)

    @sale_cancel_schema
    @action(
        detail=True,
        methods=["post"],
        url_path="cancel",
    )
    def cancel(self, request, pk=None):
        """
        Anula una venta exigiendo motivo obligatorio y permiso diferenciado
        (sales.cancel obligatorio cuando la venta ya está COMPLETED).
        """

        sale = self.get_object()
        company_id = self.get_company_id(request)

        if sale.status == Sale.SaleStatus.COMPLETED and not getattr(
            request.user, "is_superuser", False
        ):
            if not PermissionService.user_has_permission(
                request.user, "sales.cancel", company_id=company_id
            ):
                raise PermissionDenied(
                    "Se requiere el permiso 'sales.cancel' para anular una venta completada."
                )

        def _execute():
            cancel_serializer = SaleCancelSerializer(data=request.data)
            cancel_serializer.is_valid(raise_exception=True)

            try:
                cancelled = SaleService.cancel_sale(
                    sale,
                    request.user,
                    reason=cancel_serializer.validated_data["reason"],
                    cash_session_id=cancel_serializer.validated_data.get(
                        "cash_session_id"
                    ),
                )
                serializer = SaleRetrieveSerializer(cancelled)

                return self.success_response(
                    message="Venta cancelada con éxito.",
                    code="SALE_CANCELLED",
                    data=serializer.data,
                    status_code=status.HTTP_200_OK,
                )

            except ValidationError as exception:
                return self.handle_validation_error(
                    exception,
                    message="No fue posible cancelar la venta.",
                )

        return self.run_idempotent(request, f"sales.cancel.{sale.pk}", _execute)

    @sale_pay_schema
    @action(
        detail=True,
        methods=["post"],
        url_path="pay",
    )
    def pay(self, request, pk=None):
        """
        Registra un abono parcial o total a una venta completada (cartera / CxC).
        """
        sale = self.get_object()

        def _execute():
            serializer = SalePaySerializer(data=request.data)
            serializer.is_valid(raise_exception=True)

            try:
                result = SalePaymentService.register_sale_payment(
                    sale_id=sale.pk,
                    dto=serializer.to_dto(),
                    user=request.user,
                    company_id=self.get_company_id(request),
                )
                return self.success_response(
                    message="Recaudo registrado correctamente.",
                    code="SALE_PAYMENT_REGISTERED",
                    data=result,
                    status_code=status.HTTP_201_CREATED,
                )
            except ValidationError as exception:
                return self.handle_validation_error(
                    exception,
                    message="No fue posible registrar el recaudo.",
                )

        return self.run_idempotent(request, f"sales.pay.{sale.pk}", _execute)

    @sale_payments_schema
    @action(
        detail=True,
        methods=["get"],
        url_path="payments",
    )
    def payments(self, request, pk=None):
        """
        Retorna el historial consolidado de recaudos y saldo pendiente de una venta.
        """
        sale = self.get_object()
        summary = SalePaymentService.get_sale_payment_summary(
            sale.pk,
            company_id=self.get_company_id(request),
        )
        return self.success_response(
            message="Historial de pagos de la venta obtenido con éxito.",
            code="SALE_PAYMENTS_FETCHED",
            data=summary,
            status_code=status.HTTP_200_OK,
        )

    @sale_payment_reverse_schema
    @action(
        detail=True,
        methods=["post"],
        url_path=r"payments/(?P<payment_id>\d+)/reverse",
    )
    def reverse_payment(self, request, pk=None, payment_id=None):
        """
        Reversa de forma controlada y auditable un abono o recaudo específico de una venta.
        """
        sale = self.get_object()

        def _execute():
            serializer = SalePaymentReverseSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)

            try:
                result = SalePaymentService.reverse_sale_payment(
                    sale_id=sale.pk,
                    payment_id=int(payment_id),
                    reason=serializer.validated_data["reason"],
                    user=request.user,
                    company_id=self.get_company_id(request),
                    cash_session_id=serializer.validated_data.get("cash_session_id"),
                )
                return self.success_response(
                    message="Recaudo reversado correctamente.",
                    code="SALE_PAYMENT_REVERSED",
                    data=result,
                    status_code=status.HTTP_200_OK,
                )
            except ValidationError as exception:
                return self.handle_validation_error(
                    exception,
                    message="No fue posible reversar el recaudo.",
                )

        return self.run_idempotent(
            request, f"sales.reverse_payment.{sale.pk}.{payment_id}", _execute
        )

    @sale_receivables_schema
    @action(
        detail=False,
        methods=["get"],
        url_path="receivables",
    )
    def receivables(self, request):
        """
        Consulta la cartera / cuentas por cobrar de la empresa activa
        con soporte para filtro por cliente, cartera vencida y estado financiero.
        """
        company_id = self.get_company_id(request)
        raw_cust_id = request.query_params.get("customer_id")
        try:
            customer_id = int(raw_cust_id) if raw_cust_id else None
        except (TypeError, ValueError):
            customer_id = -1

        overdue = parse_bool(request.query_params.get("overdue"))
        financial_status = request.query_params.get("financial_status")
        search = request.query_params.get("search")

        qs = SaleSelector.get_receivables_queryset(
            company_id=company_id,
            customer_id=customer_id,
            overdue=overdue,
            financial_status=financial_status,
            search=search,
        )
        qs = self.isolate_queryset(qs)
        summary = SaleSelector.get_receivables_summary(qs)

        page = self.paginate_queryset(qs)
        if page is not None:
            SaleSelector.attach_payment_totals(page)
            serializer = SaleListSerializer(page, many=True)
            paginated = self.get_paginated_response(serializer.data)
            if isinstance(paginated.data, dict) and isinstance(
                paginated.data.get("data"), dict
            ):
                paginated.data["data"]["summary"] = summary
            return paginated

        SaleSelector.attach_payment_totals(qs)
        serializer = SaleListSerializer(qs, many=True)
        return self.success_response(
            message="Cartera de cuentas por cobrar obtenida correctamente.",
            code="RECEIVABLES_FETCHED",
            data={"results": serializer.data, "summary": summary},
            status_code=status.HTTP_200_OK,
        )

    @sale_receivables_aging_schema
    @action(
        detail=False,
        methods=["get"],
        url_path="receivables/aging",
        url_name="receivables-aging",
    )
    def receivables_aging(self, request):
        """
        Retorna el envejecimiento (aging) de cartera de cuentas por cobrar
        en buckets (0-30, 31-60, 61-90, +90 días) con base en fechas reales.
        """
        company_id = self.get_company_id(request)
        if company_id is None:
            return self.error_response(
                message="Se requiere una empresa activa para consultar el aging de cartera.",
                code="COMPANY_REQUIRED",
                status_code=status.HTTP_403_FORBIDDEN,
            )

        raw_cust_id = request.query_params.get("customer_id")
        try:
            customer_id = int(raw_cust_id) if raw_cust_id else None
        except (TypeError, ValueError):
            customer_id = -1

        raw_cutoff = request.query_params.get("cutoff_date")
        cutoff_date = None
        if raw_cutoff and str(raw_cutoff).strip():
            try:
                cutoff_date = date.fromisoformat(str(raw_cutoff).strip())
            except ValueError:
                return self.error_response(
                    message="La fecha de corte (cutoff_date) debe tener formato YYYY-MM-DD.",
                    code="INVALID_DATE",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )

        aging = SaleSelector.get_receivables_aging(
            company_id=company_id,
            customer_id=customer_id,
            cutoff_date=cutoff_date,
        )
        return self.success_response(
            message="Aging de cartera obtenido correctamente.",
            code="RECEIVABLES_AGING_FETCHED",
            data=aging,
            status_code=status.HTTP_200_OK,
        )

    @quick_sale_schema
    @action(
        detail=False,
        methods=["post"],
        url_path="quick-sale",
    )
    def quick_sale(self, request):
        """
        Crea y completa una venta en una única operación atómica (flujo POS).

        Realiza en una sola transacción:
        validación, creación, cálculo de totales, descuento de inventario,
        completado de venta y generación de ticket POS (y factura opcional).
        """

        def _execute():
            company_id = self.get_company_id(request)
            if company_id is None and not getattr(request.user, "is_superuser", False):
                return self.error_response(
                    message="Se requiere una empresa activa para procesar ventas POS.",
                    code="COMPANY_REQUIRED",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            serializer = SaleCreateSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)

            try:
                sale = SaleService.quick_sale(
                    serializer.to_dto(company_id=company_id),
                    request.user,
                )

                response_serializer = SaleRetrieveSerializer(sale)

                return self.success_response(
                    message="Venta POS completada exitosamente.",
                    code="QUICK_SALE_COMPLETED",
                    data=response_serializer.data,
                    status_code=status.HTTP_201_CREATED,
                )

            except ValidationError as exception:
                return self.handle_validation_error(
                    exception,
                    message="No fue posible completar la venta POS.",
                )

        return self.run_idempotent(
            request,
            "sales.quick_sale",
            _execute,
            required=True,
        )

    @sale_partial_return_schema
    @action(
        detail=True,
        methods=["post"],
        url_path="partial-return",
        url_name="partial-return",
    )
    def partial_return(self, request, pk=None):
        """
        Procesa devolución parcial de productos de la venta {id} generando Nota Crédito,
        reingreso de inventario y ajuste financiero/reembolso idempotente.
        """
        sale = self.get_object()

        def _execute():
            from apps.invoices.serializers.invoice_serializer import (
                InvoiceRetrieveSerializer,
            )

            serializer = PartialReturnSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            data = serializer.validated_data

            try:
                result = SaleService.partial_return(
                    sale.id_sale,
                    items=data["items"],
                    reason=data["reason"],
                    refund=bool(data.get("refund", False)),
                    refund_method=data.get("refund_method"),
                    cash_session_id=data.get("cash_session_id"),
                    financial_account_id=data.get("financial_account_id"),
                    user=request.user,
                    company_id=self.get_company_id(request),
                )
                return self.success_response(
                    message="Devolución parcial procesada correctamente.",
                    code="SALE_PARTIAL_RETURN_PROCESSED",
                    data={
                        "sale_id": result["sale_id"],
                        "sale_number": result["sale_number"],
                        "origin_invoice_id": result["origin_invoice_id"],
                        "origin_invoice_number": result["origin_invoice_number"],
                        "credit_note": InvoiceRetrieveSerializer(
                            result["credit_note"], context={"request": request}
                        ).data,
                        "inventory_movements": result["inventory_movements"],
                        "refund_summary": result["refund_summary"],
                        "sale_financial_summary": result["sale_financial_summary"],
                    },
                    status_code=status.HTTP_200_OK,
                )
            except ValidationError as exception:
                return self.handle_validation_error(
                    exception,
                    message="No fue posible procesar la devolución parcial.",
                )

        return self.run_idempotent(
            request,
            f"sales.partial_return.{sale.id_sale}",
            _execute,
        )

from django.core.exceptions import ValidationError
from rest_framework import status
from rest_framework.decorators import action

from apps.cash.docs.cash_docs import (
    cash_session_add_movement_schema,
    cash_session_audit_summary_schema,
    cash_session_close_schema,
    cash_session_current_schema,
    cash_session_detail_schema,
    cash_session_financial_summary_schema,
    cash_session_last_closing_balance_schema,
    cash_session_list_schema,
    cash_session_movements_schema,
    cash_session_open_schema,
)
from apps.cash.models.cash_session import CashSession
from apps.cash.selectors.cash_session_selector import CashSessionSelector
from apps.cash.serializers.cash_movement_serializer import (
    CashMovementCreateSerializer,
    CashMovementRetrieveSerializer,
)
from apps.cash.serializers.cash_session_serializer import (
    CashSessionCloseSerializer,
    CashSessionOpenSerializer,
    CashSessionRetrieveSerializer,
)
from apps.cash.services.cash_movement_service import CashMovementService
from apps.cash.services.cash_session_service import CashSessionService
from apps.core.security import HasPermission
from apps.core.views.base_viewset import BaseGenericViewSet
from apps.users.permissions import IsAuthenticatedAndActive


class CashSessionViewSet(BaseGenericViewSet):
    """
    ViewSet para manejar la apertura, cierre y movimientos manuales de caja.
    """

    http_method_names = ["get", "post", "head", "options"]
    queryset = CashSession.objects.none()
    permission_classes = [IsAuthenticatedAndActive]

    def get_permissions(self):
        permission_map = {
            "list": (IsAuthenticatedAndActive, HasPermission("cash.view")),
            "retrieve": (IsAuthenticatedAndActive, HasPermission("cash.view")),
            "open": (IsAuthenticatedAndActive, HasPermission("cash.open")),
            "close": (IsAuthenticatedAndActive, HasPermission("cash.close")),
            "current": (IsAuthenticatedAndActive, HasPermission("cash.view")),
            "add_movement": (IsAuthenticatedAndActive, HasPermission("cash.movement")),
            "movements": (IsAuthenticatedAndActive, HasPermission("cash.view")),
            "audit_summary": (IsAuthenticatedAndActive, HasPermission("cash.view")),
            "financial_summary": (IsAuthenticatedAndActive, HasPermission("cash.view")),
            "last_closing_balance": (
                IsAuthenticatedAndActive,
                HasPermission("cash.view"),
            ),
        }
        classes = permission_map.get(
            self.action, (IsAuthenticatedAndActive, HasPermission("cash.view"))
        )
        return [permission() for permission in classes]

    def get_queryset(self):
        company_id = self.get_company_id(self.request)
        qs = CashSessionSelector.get_all(company_id=company_id)
        return self.isolate_queryset(qs)

    def get_serializer_class(self):
        if self.action == "open":
            return CashSessionOpenSerializer
        if self.action == "close":
            return CashSessionCloseSerializer
        if self.action == "add_movement":
            return CashMovementCreateSerializer
        return CashSessionRetrieveSerializer

    @cash_session_list_schema
    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)

        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)

        serializer = self.get_serializer(queryset, many=True)
        return self.success_response(
            message="Sesiones obtenidas.",
            code="CASH_SESSIONS_FETCHED",
            data=serializer.data,
            status_code=status.HTTP_200_OK,
        )

    @cash_session_detail_schema
    def retrieve(self, request, *args, **kwargs):
        session = self.get_object()
        serializer = self.get_serializer(session)
        return self.success_response(
            message="Sesión obtenida.",
            code="CASH_SESSION_FETCHED",
            data=serializer.data,
            status_code=status.HTTP_200_OK,
        )

    @cash_session_current_schema
    @action(detail=False, methods=["get"], url_path="current")
    def current(self, request):
        company_id = self.get_company_id(request)
        if company_id is None and not getattr(request.user, "is_superuser", False):
            return self.error_response(
                message="No tienes una sesión de caja abierta.",
                code="NO_OPEN_SESSION",
                status_code=status.HTTP_404_NOT_FOUND,
            )
        session = CashSessionSelector.get_current_session(
            request.user, company_id=company_id
        )
        if not session:
            return self.error_response(
                message="No tienes una sesión de caja abierta.",
                code="NO_OPEN_SESSION",
                status_code=status.HTTP_404_NOT_FOUND,
            )
        serializer = self.get_serializer(session)
        return self.success_response(
            message="Sesión actual obtenida.",
            code="CURRENT_SESSION_FETCHED",
            data=serializer.data,
            status_code=status.HTTP_200_OK,
        )

    @cash_session_open_schema
    @action(detail=False, methods=["post"], url_path="open")
    def open(self, request):
        def _execute():
            company_id = self.get_company_id(request)
            if company_id is None and not getattr(request.user, "is_superuser", False):
                return self.error_response(
                    message="Se requiere una empresa activa para abrir sesiones de caja.",
                    code="COMPANY_REQUIRED",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            serializer = self.get_serializer(data=request.data)
            serializer.is_valid(raise_exception=True)

            try:
                session = CashSessionService.open_session(
                    serializer.to_dto(),
                    request.user,
                    company_id=company_id,
                )
                response_serializer = CashSessionRetrieveSerializer(session)
                return self.success_response(
                    message="Sesión abierta correctamente.",
                    code="CASH_SESSION_OPENED",
                    data=response_serializer.data,
                    status_code=status.HTTP_201_CREATED,
                )
            except ValidationError as e:
                return self.handle_validation_error(e, "Error al abrir sesión de caja.")

        return self.run_idempotent(request, "cash.open", _execute)

    @cash_session_close_schema
    @action(detail=True, methods=["post"], url_path="close")
    def close(self, request, pk=None):
        session = self.get_object()

        if session.user != request.user and not (
            request.user.is_staff or request.user.is_superuser
        ):
            return self.error_response(
                message="No tienes permiso para cerrar la sesión de caja de otro usuario.",
                code="FORBIDDEN_SESSION_CLOSE",
                status_code=status.HTTP_403_FORBIDDEN,
            )

        def _execute():
            serializer = self.get_serializer(data=request.data)
            serializer.is_valid(raise_exception=True)

            try:
                closed = CashSessionService.close_session(session, serializer.to_dto())
                response_serializer = CashSessionRetrieveSerializer(closed)
                return self.success_response(
                    message="Sesión cerrada correctamente.",
                    code="CASH_SESSION_CLOSED",
                    data=response_serializer.data,
                    status_code=status.HTTP_200_OK,
                )
            except ValidationError as e:
                return self.handle_validation_error(
                    e, "Error al cerrar sesión de caja."
                )

        return self.run_idempotent(request, f"cash.close.{session.pk}", _execute)

    @cash_session_add_movement_schema
    @action(detail=True, methods=["post"], url_path="movements")
    def add_movement(self, request, pk=None):
        session = self.get_object()

        if session.user != request.user and not (
            request.user.is_staff or request.user.is_superuser
        ):
            return self.error_response(
                message="No tienes permiso para registrar movimientos en la sesión de otro usuario.",
                code="FORBIDDEN_SESSION_MOVEMENT",
                status_code=status.HTTP_403_FORBIDDEN,
            )

        def _execute():
            serializer = self.get_serializer(data=request.data)
            serializer.is_valid(raise_exception=True)

            try:
                movement = CashMovementService.create_movement(
                    serializer.to_dto(session.id_cash_session)
                )
                response_serializer = CashMovementRetrieveSerializer(movement)
                return self.success_response(
                    message="Movimiento registrado correctamente.",
                    code="CASH_MOVEMENT_CREATED",
                    data=response_serializer.data,
                    status_code=status.HTTP_201_CREATED,
                )
            except ValidationError as e:
                return self.handle_validation_error(e, "Error al registrar movimiento.")

        return self.run_idempotent(request, f"cash.movement.{session.pk}", _execute)

    @cash_session_movements_schema
    @action(detail=True, methods=["get"], url_path="movements/list")
    def movements(self, request, pk=None):
        session = self.get_object()
        movements = CashSessionSelector.get_movements(session.id_cash_session)
        serializer = CashMovementRetrieveSerializer(movements, many=True)
        return self.success_response(
            message="Movimientos obtenidos correctamente.",
            code="CASH_MOVEMENTS_FETCHED",
            data=serializer.data,
            status_code=status.HTTP_200_OK,
        )

    @cash_session_last_closing_balance_schema
    @action(detail=False, methods=["get"], url_path="last-closing-balance")
    def last_closing_balance(self, request):
        cash_register_id = request.query_params.get("cash_register_id")
        if not cash_register_id:
            return self.error_response(
                message="Se requiere el parámetro cash_register_id.",
                code="MISSING_REGISTER_ID",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        try:
            register_id_int = int(cash_register_id)
        except (TypeError, ValueError):
            return self.error_response(
                message="El parámetro cash_register_id debe ser un entero válido.",
                code="INVALID_REGISTER_ID",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        company_id = self.get_company_id(request)
        if company_id is None and not getattr(request.user, "is_superuser", False):
            return self.error_response(
                message="Se requiere una empresa activa para consultar saldos de caja.",
                code="COMPANY_REQUIRED",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        from apps.cash.models.cash_register import CashRegister

        reg_qs = CashRegister.objects.filter(pk=register_id_int, is_active=True)
        if company_id is not None:
            reg_qs = reg_qs.filter(company_id=company_id)
        if not reg_qs.exists():
            return self.error_response(
                message="Caja registradora no encontrada.",
                code="NOT_FOUND",
                status_code=status.HTTP_404_NOT_FOUND,
            )

        last_session = CashSessionSelector.get_last_closed_session(
            register_id_int,
            company_id=company_id,
        )
        if not last_session:
            return self.success_response(
                message="No hay sesiones cerradas previas para esta caja.",
                code="NO_PREVIOUS_SESSION",
                data={
                    "last_closing_balance": "0.00",
                    "session_id": None,
                    "closed_at": None,
                },
                status_code=status.HTTP_200_OK,
            )

        balance = last_session.counted_balance or last_session.expected_balance
        return self.success_response(
            message="Último saldo de cierre obtenido.",
            code="LAST_CLOSING_BALANCE_FETCHED",
            data={
                "last_closing_balance": str(balance),
                "session_id": last_session.id_cash_session,
                "closed_at": last_session.end_time,
            },
            status_code=status.HTTP_200_OK,
        )

    @cash_session_audit_summary_schema
    @action(detail=True, methods=["get"], url_path="audit-summary")
    def audit_summary(self, request, pk=None):
        session = self.get_object()
        summary = CashSessionSelector.get_session_audit_summary(session.pk)
        return self.success_response(
            message="Resumen de auditoría de sesión obtenido.",
            code="SESSION_AUDIT_SUMMARY_FETCHED",
            data=summary,
            status_code=status.HTTP_200_OK,
        )

    @cash_session_financial_summary_schema
    @action(detail=False, methods=["get"], url_path="financial-summary")
    def financial_summary(self, request):
        company_id = self.get_company_id(request)
        is_superuser = bool(getattr(request.user, "is_superuser", False))
        summary = CashSessionSelector.get_financial_summary(
            company_id=company_id,
            allow_all=is_superuser and company_id is None,
        )
        return self.success_response(
            message="Resumen financiero obtenido.",
            code="FINANCIAL_SUMMARY_FETCHED",
            data=summary,
            status_code=status.HTTP_200_OK,
        )

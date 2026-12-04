from django.core.exceptions import ValidationError
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.filters import OrderingFilter, SearchFilter

from apps.configuration.constants import (
    CATEGORY_METADATA,
    COMPANY_PARAMETERS_CATALOG,
)
from apps.configuration.docs.company_parameter_docs import (
    company_parameter_bulk_save_schema,
    company_parameter_catalog_schema,
    company_parameter_create_schema,
    company_parameter_delete_schema,
    company_parameter_detail_schema,
    company_parameter_list_schema,
    company_parameter_operational_schema,
    company_parameter_partial_update_schema,
    company_parameter_reset_schema,
    company_parameter_restore_schema,
    company_parameter_summary_schema,
    company_parameter_update_schema,
)
from apps.configuration.models import CompanyParameter
from apps.configuration.selectors.company_parameter_selector import (
    CompanyParameterSelector,
)
from apps.configuration.serializers import (
    CompanyParameterBulkSerializer,
    CompanyParameterCreateSerializer,
    CompanyParameterSerializer,
    CompanyParameterUpdateSerializer,
)
from apps.configuration.services import CompanyParameterService
from apps.core.security import HasPermission
from apps.core.views.base_viewset import BaseViewSet
from apps.users.permissions import IsAuthenticatedAndActive


class CompanyParameterViewSet(BaseViewSet):
    """
    ViewSet encargado de administrar los parámetros de configuración empresarial (Multi-Tenant).
    Proporciona CRUD completo, resumen categorizado, catálogo del ERP, guardado masivo
    y restablecimiento a valores predeterminados.

    Hereda de BaseViewSet (ModelViewSet) para que el router DRF registre automáticamente
    las acciones list, create, retrieve, update, partial_update y destroy.
    Las operaciones de escritura se delegan explícitamente al servicio sin usar
    perform_create/perform_update del BaseViewSet.
    """

    queryset = CompanyParameter.objects.all()
    permission_classes = [IsAuthenticatedAndActive]
    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = ["key", "description", "category"]
    ordering_fields = ["key", "category", "created_at"]

    def get_permissions(self):
        """
        Retorna los permisos requeridos según la acción solicitada.
        """
        read_actions = ("list", "retrieve", "summary", "catalog")
        write_actions = (
            "create",
            "update",
            "partial_update",
            "destroy",
            "restore",
            "bulk_save",
            "reset",
        )

        if self.action == "operational":
            classes = (IsAuthenticatedAndActive,)
        elif self.action in read_actions:
            classes = (IsAuthenticatedAndActive, HasPermission("settings.view"))
        elif self.action in write_actions:
            classes = (IsAuthenticatedAndActive, HasPermission("settings.update"))
        else:
            classes = (IsAuthenticatedAndActive, HasPermission("settings.view"))

        return [permission() for permission in classes]

    def get_queryset(self):
        """
        Retorna el queryset aislado por la empresa activa del contexto multi-tenant.
        """
        company_id = self.get_company_id(self.request)
        if company_id:
            return CompanyParameterSelector.get_by_company(
                company_id=company_id, include_deleted=False
            )
        return CompanyParameter.objects.none()

    def get_serializer_class(self):
        """
        Retorna el serializer correspondiente según la acción.
        """
        if self.action == "create":
            return CompanyParameterCreateSerializer
        if self.action in ("update", "partial_update"):
            return CompanyParameterUpdateSerializer
        if self.action == "bulk_save":
            return CompanyParameterBulkSerializer
        return CompanyParameterSerializer

    # ──────────────────────────────────────────────────────────────────────────
    # OPERACIONES DE LECTURA
    # ──────────────────────────────────────────────────────────────────────────

    @company_parameter_list_schema
    def list(self, request, *args, **kwargs):
        """
        Lista todos los parámetros personalizados de la empresa activa.
        """
        queryset = self.get_queryset()

        # Filtro opcional por categoría
        category = request.query_params.get("category")
        if category:
            queryset = queryset.filter(category=category.strip().upper())

        queryset = self.filter_queryset(queryset)
        page = self.paginate_queryset(queryset)

        if page is not None:
            serializer = CompanyParameterSerializer(page, many=True)
            return self.get_paginated_response(serializer.data)

        serializer = CompanyParameterSerializer(queryset, many=True)
        return self.success_response(
            message="Parámetros de empresa obtenidos correctamente.",
            code="COMPANY_PARAMETERS_FETCHED",
            data=serializer.data,
            status_code=status.HTTP_200_OK,
        )

    @company_parameter_detail_schema
    def retrieve(self, request, pk=None, *args, **kwargs):
        """
        Obtiene el detalle de un parámetro empresarial por ID con verificación de tenant.
        """
        company_id = self.get_company_id(request)
        param = CompanyParameterSelector.get_by_id(
            param_id=pk, company_id=company_id
        )
        serializer = CompanyParameterSerializer(param)
        return self.success_response(
            message="Parámetro de empresa obtenido correctamente.",
            code="COMPANY_PARAMETER_FETCHED",
            data=serializer.data,
            status_code=status.HTTP_200_OK,
        )

    @company_parameter_summary_schema
    @action(detail=False, methods=["get"], url_path="summary")
    def summary(self, request):
        """
        Retorna el resumen completo de configuración categorizada para la empresa activa.
        """
        company_id = self.get_company_id(request)
        if not company_id:
            return self.error_response(
                message="Se requiere un contexto de empresa activa (X-Company-ID).",
                code="COMPANY_CONTEXT_REQUIRED",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        try:
            summary_data = CompanyParameterService.get_company_configuration_summary(
                company_id=company_id,
            )
            return self.success_response(
                message="Configuración empresarial obtenida exitosamente.",
                code="COMPANY_CONFIGURATION_SUMMARY_FETCHED",
                data=summary_data,
                status_code=status.HTTP_200_OK,
            )
        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible obtener la configuración empresarial.",
            )

    @company_parameter_operational_schema
    @action(detail=False, methods=["get"], url_path="operational")
    def operational(self, request):
        """
        Retorna parámetros operativos no sensibles de la empresa activa
        para módulos como POS, ventas e inventario.
        """
        company_id = self.get_company_id(request)
        if not company_id:
            return self.error_response(
                message="Se requiere un contexto de empresa activa (X-Company-ID).",
                code="COMPANY_CONTEXT_REQUIRED",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        try:
            operational_data = CompanyParameterService.get_operational_parameters(
                company_id=company_id,
            )
            return self.success_response(
                message="Parámetros operativos obtenidos exitosamente.",
                code="COMPANY_OPERATIONAL_PARAMETERS_FETCHED",
                data=operational_data,
                status_code=status.HTTP_200_OK,
            )
        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible obtener los parámetros operativos.",
            )

    @company_parameter_catalog_schema
    @action(detail=False, methods=["get"], url_path="catalog")
    def catalog(self, request):
        """
        Retorna el catálogo completo de parámetros empresariales configurables,
        organizado por categorías con metadatos para renderizado dinámico en el frontend.
        """
        catalog_result = []
        for cat_key, meta in CATEGORY_METADATA.items():
            params_in_cat = {
                k: v
                for k, v in COMPANY_PARAMETERS_CATALOG.items()
                if v.get("category") == cat_key
            }
            catalog_result.append(
                {
                    "category": cat_key,
                    "label": meta["label"],
                    "icon": meta["icon"],
                    "description": meta["description"],
                    "order": meta["order"],
                    "parameters": [
                        {
                            "key": k,
                            "label": v.get("label", k),
                            "description": v.get("description", ""),
                            "data_type": v.get("data_type", "STRING"),
                            "input_type": v.get("input_type", "text"),
                            "default": v.get("default"),
                            "options": v.get("options", []),
                            "min": v.get("min"),
                            "max": v.get("max"),
                            "step": v.get("step"),
                        }
                        for k, v in params_in_cat.items()
                    ],
                }
            )

        catalog_result.sort(key=lambda c: c["order"])

        return self.success_response(
            message="Catálogo de parámetros empresariales obtenido exitosamente.",
            code="COMPANY_PARAMETERS_CATALOG_FETCHED",
            data=catalog_result,
            status_code=status.HTTP_200_OK,
        )

    # ──────────────────────────────────────────────────────────────────────────
    # OPERACIONES DE ESCRITURA
    # ──────────────────────────────────────────────────────────────────────────

    @company_parameter_create_schema
    def create(self, request, *args, **kwargs):
        """
        Crea una personalización de parámetro para la empresa activa.
        """
        company_id = self.get_company_id(request)
        if not company_id:
            return self.error_response(
                message="Se requiere un contexto de empresa activa (X-Company-ID).",
                code="COMPANY_CONTEXT_REQUIRED",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        serializer = CompanyParameterCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            param = CompanyParameterService.create_parameter(
                serializer.to_dto(company_id=company_id), user=request.user
            )
            response_serializer = CompanyParameterSerializer(param)
            return self.success_response(
                message="Parámetro de empresa creado correctamente.",
                code="COMPANY_PARAMETER_CREATED",
                data=response_serializer.data,
                status_code=status.HTTP_201_CREATED,
            )
        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible crear el parámetro empresarial.",
            )

    @company_parameter_update_schema
    def update(self, request, pk=None, *args, **kwargs):
        """
        Actualiza completamente un parámetro empresarial existente.
        """
        company_id = self.get_company_id(request)
        param = CompanyParameterSelector.get_by_id(
            param_id=pk, company_id=company_id
        )
        serializer = CompanyParameterUpdateSerializer(param, data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            param = CompanyParameterService.update_parameter(
                param, serializer.to_dto(), user=request.user
            )
            response_serializer = CompanyParameterSerializer(param)
            return self.success_response(
                message="Parámetro de empresa actualizado correctamente.",
                code="COMPANY_PARAMETER_UPDATED",
                data=response_serializer.data,
                status_code=status.HTTP_200_OK,
            )
        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible actualizar el parámetro empresarial.",
            )

    @company_parameter_partial_update_schema
    def partial_update(self, request, pk=None, *args, **kwargs):
        """
        Actualiza parcialmente un parámetro empresarial existente.
        """
        company_id = self.get_company_id(request)
        param = CompanyParameterSelector.get_by_id(
            param_id=pk, company_id=company_id
        )
        serializer = CompanyParameterUpdateSerializer(
            param, data=request.data, partial=True
        )
        serializer.is_valid(raise_exception=True)

        try:
            param = CompanyParameterService.update_parameter(
                param, serializer.to_dto(), user=request.user
            )
            response_serializer = CompanyParameterSerializer(param)
            return self.success_response(
                message="Parámetro de empresa actualizado parcialmente.",
                code="COMPANY_PARAMETER_PARTIAL_UPDATED",
                data=response_serializer.data,
                status_code=status.HTTP_200_OK,
            )
        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible actualizar el parámetro empresarial.",
            )

    @company_parameter_delete_schema
    def destroy(self, request, pk=None, *args, **kwargs):
        """
        Desactiva lógicamente un parámetro empresarial (retoma valor global).
        """
        company_id = self.get_company_id(request)
        param = CompanyParameterSelector.get_by_id(
            param_id=pk, company_id=company_id
        )

        try:
            CompanyParameterService.deactivate_parameter(param, user=request.user)
            return self.success_response(
                message="Parámetro desactivado correctamente. Se retomará el valor global.",
                code="COMPANY_PARAMETER_DELETED",
                status_code=status.HTTP_200_OK,
            )
        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible desactivar el parámetro empresarial.",
            )

    @company_parameter_restore_schema
    @action(detail=True, methods=["post"], url_path="restore")
    def restore(self, request, pk=None):
        """
        Restaura un parámetro empresarial previamente desactivado.
        """
        company_id = self.get_company_id(request)
        param = CompanyParameterSelector.get_by_id(
            param_id=pk, company_id=company_id, include_deleted=True
        )

        try:
            restored = CompanyParameterService.restore_parameter(
                param, user=request.user
            )
            serializer = CompanyParameterSerializer(restored)
            return self.success_response(
                message="Parámetro empresarial restaurado correctamente.",
                code="COMPANY_PARAMETER_RESTORED",
                data=serializer.data,
                status_code=status.HTTP_200_OK,
            )
        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible restaurar el parámetro empresarial.",
            )

    @company_parameter_bulk_save_schema
    @action(detail=False, methods=["post"], url_path="bulk-save")
    def bulk_save(self, request):
        """
        Guarda o actualiza múltiples parámetros de la empresa en una sola transacción.
        """
        company_id = self.get_company_id(request)
        if not company_id:
            return self.error_response(
                message="Se requiere un contexto de empresa activa (X-Company-ID).",
                code="COMPANY_CONTEXT_REQUIRED",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        serializer = CompanyParameterBulkSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            saved = CompanyParameterService.bulk_save_category(
                company_id=company_id,
                items=serializer.to_dto_list(),
                user=request.user,
            )
            response_serializer = CompanyParameterSerializer(saved, many=True)
            return self.success_response(
                message=f"{len(saved)} parámetro(s) guardado(s) exitosamente.",
                code="COMPANY_PARAMETERS_BULK_SAVED",
                data=response_serializer.data,
                status_code=status.HTTP_200_OK,
            )
        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible guardar los parámetros masivamente.",
            )

    @company_parameter_reset_schema
    @action(detail=True, methods=["post"], url_path="reset")
    def reset(self, request, pk=None):
        """
        Restablece un parámetro al valor global o predeterminado del sistema.
        """
        company_id = self.get_company_id(request)
        param = CompanyParameterSelector.get_by_id(
            param_id=pk, company_id=company_id, include_deleted=True
        )

        try:
            CompanyParameterService.reset_to_default(
                company_id=company_id, key=param.key, user=request.user
            )
            return self.success_response(
                message=f"Parámetro '{param.key}' restablecido al valor predeterminado.",
                code="COMPANY_PARAMETER_RESET",
                status_code=status.HTTP_200_OK,
            )
        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible restablecer el parámetro.",
            )

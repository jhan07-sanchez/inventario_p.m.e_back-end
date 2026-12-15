from django.core.exceptions import ValidationError
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.filters import OrderingFilter, SearchFilter

from apps.core.security import HasPermission
from apps.core.views.base_viewset import BaseViewSet
from apps.invoices.docs.invoice_template_docs import (
    invoice_template_create_schema,
    invoice_template_delete_schema,
    invoice_template_list_schema,
    invoice_template_patch_schema,
    invoice_template_preview_schema,
    invoice_template_put_schema,
    invoice_template_restore_schema,
    invoice_template_retrieve_schema,
    invoice_template_set_default_schema,
)
from apps.invoices.models import InvoiceTemplate
from apps.invoices.selectors.invoice_template_selector import InvoiceTemplateSelector
from apps.invoices.serializers.invoice_template_serializer import (
    InvoiceTemplateCreateSerializer,
    InvoiceTemplateListSerializer,
    InvoiceTemplatePreviewDraftSerializer,
    InvoiceTemplatePreviewResponseSerializer,
    InvoiceTemplatePreviewSerializer,
    InvoiceTemplateRetrieveSerializer,
    InvoiceTemplateUpdateSerializer,
)
from apps.invoices.services.invoice_template_service import InvoiceTemplateService
from apps.users.permissions import IsAuthenticatedAndActive


class InvoiceTemplateViewSet(BaseViewSet):
    """
    ViewSet encargado de administrar las plantillas de facturación del sistema.
    """

    queryset = InvoiceTemplate.objects.none()

    permission_classes = [IsAuthenticatedAndActive]
    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = ["name", "document_type"]

    def get_permissions(self):
        """
        Retorna los permisos requeridos según la acción.
        Permite acceso desde el módulo de Facturación o desde el Centro de Configuración.
        """
        view_perm = HasPermission("invoices.view") | HasPermission("settings.view")
        create_perm = HasPermission("invoices.create") | HasPermission(
            "settings.update"
        )
        update_perm = HasPermission("invoices.update") | HasPermission(
            "settings.update"
        )
        delete_perm = HasPermission("invoices.delete") | HasPermission(
            "settings.update"
        )

        permission_map = {
            "list": (IsAuthenticatedAndActive, view_perm),
            "retrieve": (IsAuthenticatedAndActive, view_perm),
            "preview": (IsAuthenticatedAndActive, view_perm),
            "preview_draft": (IsAuthenticatedAndActive, view_perm),
            "variables": (IsAuthenticatedAndActive, view_perm),
            "starter_template": (IsAuthenticatedAndActive, view_perm),
            "create": (IsAuthenticatedAndActive, create_perm),
            "update": (IsAuthenticatedAndActive, update_perm),
            "partial_update": (IsAuthenticatedAndActive, update_perm),
            "set_default": (IsAuthenticatedAndActive, update_perm),
            "destroy": (IsAuthenticatedAndActive, delete_perm),
            "restore": (IsAuthenticatedAndActive, update_perm),
        }

        classes = permission_map.get(
            self.action,
            (IsAuthenticatedAndActive, view_perm),
        )

        return [permission() for permission in classes]

    def get_queryset(self):
        """
        Retorna el queryset de plantillas aislado estrictamente por empresa activa.
        """
        company_id = self.get_company_id(self.request)
        is_superuser = bool(getattr(self.request.user, "is_superuser", False))
        if company_id is None and not is_superuser:
            return InvoiceTemplate.objects.none()
        return InvoiceTemplateSelector.get_templates(
            company_id=company_id,
            include_global=True,
            allow_all=is_superuser and company_id is None,
        )

    def _get_template_for_mutation(
        self, request, pk, *, include_deleted: bool = False
    ) -> InvoiceTemplate:
        company_id = self.get_company_id(request)
        is_superuser = bool(getattr(request.user, "is_superuser", False))
        if company_id is None and not is_superuser:
            raise PermissionDenied(
                "Se requiere una empresa activa para modificar plantillas de facturación."
            )
        template = InvoiceTemplateSelector.get_by_id(
            pk,
            include_deleted=include_deleted,
            company_id=company_id,
            include_global=False,
            allow_all=is_superuser and company_id is None,
        )
        return template

    def get_serializer_class(self):
        """
        Retorna el serializer correspondiente según la acción ejecutada.
        """
        if self.action == "list":
            return InvoiceTemplateListSerializer

        if self.action == "retrieve":
            return InvoiceTemplateRetrieveSerializer

        if self.action == "create":
            return InvoiceTemplateCreateSerializer

        if self.action in ("update", "partial_update"):
            return InvoiceTemplateUpdateSerializer

        if self.action == "preview":
            return InvoiceTemplatePreviewSerializer

        if self.action == "preview_draft":
            return InvoiceTemplatePreviewDraftSerializer

        return InvoiceTemplateRetrieveSerializer

    @invoice_template_list_schema
    def list(self, request, *args, **kwargs):
        """
        Lista todas las plantillas de facturación de forma paginada o general.
        """
        queryset = self.filter_queryset(
            self.get_queryset(),
        )

        page = self.paginate_queryset(
            queryset,
        )

        if page is not None:
            serializer = self.get_serializer(
                page,
                many=True,
            )
            return self.get_paginated_response(
                serializer.data,
            )

        serializer = self.get_serializer(
            queryset,
            many=True,
        )

        return self.success_response(
            message="Plantillas recuperadas correctamente.",
            code="INVOICE_TEMPLATES_FETCHED",
            data=serializer.data,
            status_code=status.HTTP_200_OK,
        )

    @invoice_template_retrieve_schema
    def retrieve(self, request, *args, **kwargs):
        """
        Obtiene el detalle de una plantilla específica dentro del tenant.
        """
        template = self.get_object()

        serializer = self.get_serializer(
            template,
        )

        return self.success_response(
            message="Plantilla recuperada correctamente.",
            code="INVOICE_TEMPLATE_FETCHED",
            data=serializer.data,
            status_code=status.HTTP_200_OK,
        )

    @invoice_template_create_schema
    def create(self, request, *args, **kwargs):
        """
        Crea una nueva plantilla de factura dentro del tenant activo.
        """
        company_id = self.get_company_id(request)
        if company_id is None and not getattr(request.user, "is_superuser", False):
            return self.error_response(
                message="Se requiere una empresa activa para crear plantillas de facturación.",
                code="COMPANY_REQUIRED",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        serializer = self.get_serializer(
            data=request.data,
        )

        serializer.is_valid(
            raise_exception=True,
        )

        dto = serializer.to_dto()

        try:
            template = InvoiceTemplateService.create_template(
                dto, company_id=company_id
            )

            response_serializer = InvoiceTemplateRetrieveSerializer(
                template,
            )

            return self.success_response(
                message="Plantilla creada exitosamente.",
                code="INVOICE_TEMPLATE_CREATED",
                data=response_serializer.data,
                status_code=status.HTTP_201_CREATED,
            )

        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible crear la plantilla.",
            )

    @invoice_template_put_schema
    def update(self, request, *args, **kwargs):
        return self.partial_update(request, *args, **kwargs)

    @invoice_template_patch_schema
    def partial_update(self, request, *args, **kwargs):
        """
        Actualiza parcialmente una plantilla de factura dentro del tenant.
        """
        template = self._get_template_for_mutation(request, kwargs["pk"])

        serializer = self.get_serializer(
            template,
            data=request.data,
            partial=True,
        )

        serializer.is_valid(
            raise_exception=True,
        )

        dto = serializer.to_dto()

        try:
            updated_template = InvoiceTemplateService.update_template(
                template=template,
                dto=dto,
            )

            response_serializer = InvoiceTemplateRetrieveSerializer(
                updated_template,
            )

            return self.success_response(
                message="Plantilla actualizada correctamente.",
                code="INVOICE_TEMPLATE_UPDATED",
                data=response_serializer.data,
                status_code=status.HTTP_200_OK,
            )

        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible actualizar la plantilla.",
            )

    @invoice_template_delete_schema
    def destroy(self, request, *args, **kwargs):
        """
        Realiza la desactivación lógica de una plantilla de factura dentro del tenant.
        """
        template = self._get_template_for_mutation(request, kwargs["pk"])

        try:
            InvoiceTemplateService.deactivate_template(template)

            return self.success_response(
                message="Plantilla desactivada correctamente.",
                code="INVOICE_TEMPLATE_DEACTIVATED",
                status_code=status.HTTP_200_OK,
            )

        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible desactivar la plantilla.",
            )

    @invoice_template_restore_schema
    @action(
        detail=True,
        methods=["post"],
        url_path="restore",
    )
    def restore(self, request, pk=None):
        """
        Restaura una plantilla de factura previamente desactivada.
        """
        template = self._get_template_for_mutation(
            request,
            pk,
            include_deleted=True,
        )

        try:
            InvoiceTemplateService.restore_template(template)
            serializer = InvoiceTemplateRetrieveSerializer(template)

            return self.success_response(
                message="Plantilla restaurada correctamente.",
                code="INVOICE_TEMPLATE_RESTORED",
                data=serializer.data,
                status_code=status.HTTP_200_OK,
            )

        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible restaurar la plantilla.",
            )

    @invoice_template_preview_schema
    @action(
        detail=True,
        methods=["post"],
        url_path="preview",
    )
    def preview(self, request, pk=None):
        """
        Genera una vista previa HTML de la plantilla utilizando datos de muestra.
        """
        template = self.get_object()
        serializer = InvoiceTemplatePreviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        sample_data = serializer.validated_data.get("sample_data")

        try:
            preview_data = InvoiceTemplateService.preview_template(
                template=template,
                sample_data=sample_data,
                request=request,
                company_id=self.get_company_id(request),
            )
            response_serializer = InvoiceTemplatePreviewResponseSerializer(preview_data)
            return self.success_response(
                message="Vista previa de plantilla generada correctamente.",
                code="INVOICE_TEMPLATE_PREVIEW_GENERATED",
                data=response_serializer.data,
                status_code=status.HTTP_200_OK,
            )
        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible generar la vista previa.",
            )

    @action(
        detail=False,
        methods=["post"],
        url_path="preview-draft",
    )
    def preview_draft(self, request):
        """
        Genera una vista previa HTML segura para un borrador no guardado del editor visual.
        """
        serializer = InvoiceTemplatePreviewDraftSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        v = serializer.validated_data

        try:
            preview_data = InvoiceTemplateService.render_preview_sections(
                document_type=v["document_type"],
                name=v.get("name", "Vista Previa"),
                header_content=v.get("header_content", ""),
                body_content=v.get("body_content", ""),
                footer_content=v.get("footer_content", ""),
                company_id=self.get_company_id(request),
                sample_data=v.get("sample_data"),
                request=request,
                template_id=None,
            )
            response_serializer = InvoiceTemplatePreviewResponseSerializer(preview_data)
            return self.success_response(
                message="Vista previa de borrador generada correctamente.",
                code="INVOICE_TEMPLATE_DRAFT_PREVIEW_GENERATED",
                data=response_serializer.data,
                status_code=status.HTTP_200_OK,
            )
        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="La plantilla contiene errores de sintaxis o seguridad.",
            )

    @action(
        detail=False,
        methods=["get"],
        url_path="variables",
    )
    def variables(self, request):
        """Retorna el catálogo de variables seguras soportadas por el motor de plantillas."""
        return self.success_response(
            message="Variables de plantilla obtenidas correctamente.",
            code="INVOICE_TEMPLATE_VARIABLES_FETCHED",
            data=InvoiceTemplateService.get_variables_catalog(),
            status_code=status.HTTP_200_OK,
        )

    @action(
        detail=False,
        methods=["get"],
        url_path="starter-template",
    )
    def starter_template(self, request):
        """Retorna la plantilla base recomendada según el tipo de documento."""
        doc_type = request.query_params.get(
            "document_type", InvoiceTemplate.DocumentType.SALE_INVOICE
        )
        if doc_type not in InvoiceTemplate.DocumentType.values:
            return self.error_response(
                message="Tipo de documento inválido.",
                code="INVALID_DOCUMENT_TYPE",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        return self.success_response(
            message="Plantilla base obtenida correctamente.",
            code="INVOICE_TEMPLATE_STARTER_FETCHED",
            data=InvoiceTemplateService.get_default_starter_template(doc_type),
            status_code=status.HTTP_200_OK,
        )

    @invoice_template_set_default_schema
    @action(
        detail=True,
        methods=["post"],
        url_path="set-default",
    )
    def set_default(self, request, pk=None):
        """
        Establece esta plantilla como la predeterminada para su tipo de documento.
        """
        template = self._get_template_for_mutation(request, pk)

        try:
            updated_template = InvoiceTemplateService.set_default(template)
            serializer = InvoiceTemplateRetrieveSerializer(updated_template)
            return self.success_response(
                message=f"Plantilla establecida como predeterminada para {template.get_document_type_display()}.",
                code="INVOICE_TEMPLATE_SET_DEFAULT_SUCCESS",
                data=serializer.data,
                status_code=status.HTTP_200_OK,
            )
        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible establecer la plantilla como predeterminada.",
            )

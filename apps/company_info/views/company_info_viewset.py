from django.core.exceptions import ValidationError
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.parsers import MultiPartParser

from apps.company_info.docs.company_info_docs import (
    company_info_create_schema,
    company_info_current_schema,
    company_info_delete_schema,
    company_info_detail_schema,
    company_info_list_schema,
    company_info_my_companies_schema,
    company_info_partial_update_schema,
    company_info_remove_logo_schema,
    company_info_update_schema,
    company_info_upload_logo_schema,
)
from apps.company_info.models import CompanyInfo
from apps.company_info.selectors.company_info_selector import CompanyInfoSelector
from apps.company_info.serializers.company_info_serializer import (
    CompanyInfoCreateSerializer,
    CompanyInfoSerializer,
    CompanyInfoUpdateSerializer,
)
from apps.company_info.services.company_info_service import CompanyInfoService
from apps.core.security import HasPermission
from apps.core.views.base_viewset import BaseViewSet
from apps.users.permissions import IsAuthenticatedAndActive


class CompanyInfoViewSet(BaseViewSet):
    """
    ViewSet encargado de administrar la información de la empresa.
    """

    queryset = CompanyInfo.objects.all()
    permission_classes = [IsAuthenticatedAndActive]

    def get_permissions(self):
        """
        Retorna los permisos requeridos según la acción.
        """
        permission_map = {
            "list": (
                IsAuthenticatedAndActive,
                HasPermission("settings.view"),
            ),
            "retrieve": (
                IsAuthenticatedAndActive,
                HasPermission("settings.view"),
            ),
            "current": (
                IsAuthenticatedAndActive,
                # Cualquier usuario autenticado debería poder ver la info actual
                # para reportes o tickets, pero limitamos a view si es necesario
                HasPermission("settings.view"),
            ),
            "my_companies": (IsAuthenticatedAndActive,),
            "create": (
                IsAuthenticatedAndActive,
                HasPermission("settings.update"),
            ),
            "update": (
                IsAuthenticatedAndActive,
                HasPermission("settings.update"),
            ),
            "partial_update": (
                IsAuthenticatedAndActive,
                HasPermission("settings.update"),
            ),
            "destroy": (
                IsAuthenticatedAndActive,
                HasPermission("settings.update"),
            ),
            "upload_logo": (
                IsAuthenticatedAndActive,
                HasPermission("settings.update"),
            ),
            "remove_logo": (
                IsAuthenticatedAndActive,
                HasPermission("settings.update"),
            ),
        }

        classes = permission_map.get(
            self.action,
            (
                IsAuthenticatedAndActive,
                HasPermission("settings.view"),
            ),
        )

        return [permission() for permission in classes]

    def get_queryset(self):
        """
        Retorna el queryset de empresas aislado estrictamente según el usuario y contexto activo.
        """
        qs = CompanyInfoSelector.get_all()
        user = getattr(self.request, "user", None)
        if not user or not getattr(user, "is_authenticated", False):
            return qs.none()

        company_id = self.get_company_id(self.request)
        if company_id is not None:
            return qs.filter(pk=company_id)

        if getattr(user, "is_superuser", False):
            return qs

        return qs.filter(
            memberships__user=user,
            memberships__is_active=True,
            memberships__status="ACTIVE",
        ).distinct()

    def get_serializer_class(self):
        """
        Retorna el serializer correspondiente según la acción.
        """
        if self.action == "create":
            return CompanyInfoCreateSerializer
        if self.action in ("update", "partial_update"):
            return CompanyInfoUpdateSerializer
        return CompanyInfoSerializer

    @company_info_list_schema
    def list(self, request, *args, **kwargs):
        """
        Lista la información de la empresa (singleton).
        """
        queryset = self.get_queryset()
        serializer = self.get_serializer(queryset, many=True)
        return self.success_response(
            message="Información de empresa obtenida correctamente.",
            code="COMPANY_INFO_FETCHED",
            data=serializer.data,
            status_code=status.HTTP_200_OK,
        )

    @company_info_detail_schema
    def retrieve(self, request, *args, **kwargs):
        """
        Obtiene el detalle de una empresa por ID dentro del ámbito autorizado.
        """
        company = self.get_queryset().filter(pk=kwargs["pk"]).first()
        if not company:
            return self.error_response(
                message="Empresa no encontrada.",
                code="NOT_FOUND",
                status_code=status.HTTP_404_NOT_FOUND,
            )
        serializer = self.get_serializer(company)
        return self.success_response(
            message="Información de empresa obtenida correctamente.",
            code="COMPANY_INFO_FETCHED",
            data=serializer.data,
            status_code=status.HTTP_200_OK,
        )

    @company_info_current_schema
    @action(detail=False, methods=["get"], url_path="current")
    def current(self, request):
        """
        Obtiene la información de la empresa activa del contexto del usuario.
        """
        company_id = self.get_company_id(request)
        if company_id is not None:
            company = CompanyInfoSelector.get_current(company_id=company_id)
        elif getattr(request.user, "is_superuser", False):
            company = CompanyInfoSelector.get_current()
        else:
            company = None

        if not company:
            return self.error_response(
                message="No hay empresa configurada o autorizada en el contexto actual.",
                code="NOT_FOUND",
                status_code=status.HTTP_404_NOT_FOUND,
            )
        serializer = self.get_serializer(company)
        return self.success_response(
            message="Información de empresa actual obtenida correctamente.",
            code="COMPANY_INFO_FETCHED",
            data=serializer.data,
            status_code=status.HTTP_200_OK,
        )

    @company_info_my_companies_schema
    @action(detail=False, methods=["get"], url_path="my-companies")
    def my_companies(self, request):
        """
        Retorna el listado de empresas a las que pertenece el usuario autenticado (Company Switcher).
        """
        user = request.user
        from apps.users.models import CompanyMembership

        if getattr(user, "is_superuser", False):
            companies = CompanyInfoSelector.get_all()
            data = [
                {
                    "id_company": c.id_company,
                    "uuid": str(c.uuid),
                    "business_name": c.business_name,
                    "trade_name": c.trade_name,
                    "tax_id": c.tax_id,
                    "logo": request.build_absolute_uri(c.logo.url) if c.logo else None,
                    "role_name": "Superadministrador",
                    "is_owner": True,
                    "status": c.status,
                }
                for c in companies
            ]
        else:
            memberships = (
                CompanyMembership.objects.filter(
                    user=user,
                    is_active=True,
                    status=CompanyMembership.MembershipStatus.ACTIVE,
                    company__is_active=True,
                )
                .exclude(company__status=CompanyInfo.CompanyStatus.CANCELLED)
                .select_related("company", "role")
                .order_by("-is_owner", "company__business_name")
            )
            data = [
                {
                    "id_company": m.company.id_company,
                    "uuid": str(m.company.uuid),
                    "business_name": m.company.business_name,
                    "trade_name": m.company.trade_name,
                    "tax_id": m.company.tax_id,
                    "logo": request.build_absolute_uri(m.company.logo.url)
                    if m.company.logo
                    else None,
                    "role_name": m.role.role_name,
                    "id_role": m.role.id_role,
                    "is_owner": m.is_owner,
                    "status": m.company.status,
                }
                for m in memberships
            ]

        return self.success_response(
            message="Empresas del usuario obtenidas correctamente.",
            code="USER_COMPANIES_FETCHED",
            data=data,
            status_code=status.HTTP_200_OK,
        )

    @company_info_create_schema
    def create(self, request, *args, **kwargs):
        """
        Crea una nueva organización o empresa en el SaaS.
        """
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            company = CompanyInfoService.create_company_info(
                serializer.to_dto(),
                owner_user=request.user if request.user.is_authenticated else None,
            )
            response_serializer = CompanyInfoSerializer(
                company, context={"request": request}
            )
            return self.success_response(
                message="Información de empresa creada correctamente.",
                code="COMPANY_INFO_CREATED",
                data=response_serializer.data,
                status_code=status.HTTP_201_CREATED,
            )
        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible crear la empresa.",
            )

    @company_info_update_schema
    def update(self, request, *args, **kwargs):
        """
        Actualiza completamente la empresa.
        """
        company = self.get_queryset().filter(pk=kwargs["pk"]).first()
        if not company:
            return self.error_response(
                message="Empresa no encontrada.",
                code="NOT_FOUND",
                status_code=status.HTTP_404_NOT_FOUND,
            )

        serializer = self.get_serializer(company, data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            company = CompanyInfoService.update_company_info(
                company, serializer.to_dto()
            )
            response_serializer = CompanyInfoSerializer(
                company, context={"request": request}
            )
            return self.success_response(
                message="Información de empresa actualizada correctamente.",
                code="COMPANY_INFO_UPDATED",
                data=response_serializer.data,
                status_code=status.HTTP_200_OK,
            )
        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible actualizar la empresa.",
            )

    @company_info_partial_update_schema
    def partial_update(self, request, *args, **kwargs):
        """
        Actualiza parcialmente la empresa.
        """
        company = self.get_queryset().filter(pk=kwargs["pk"]).first()
        if not company:
            return self.error_response(
                message="Empresa no encontrada.",
                code="NOT_FOUND",
                status_code=status.HTTP_404_NOT_FOUND,
            )

        serializer = self.get_serializer(company, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)

        try:
            company = CompanyInfoService.update_company_info(
                company, serializer.to_dto()
            )
            response_serializer = CompanyInfoSerializer(
                company, context={"request": request}
            )
            return self.success_response(
                message="Información de empresa actualizada parcialmente.",
                code="COMPANY_INFO_PARTIAL_UPDATED",
                data=response_serializer.data,
                status_code=status.HTTP_200_OK,
            )
        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible actualizar la empresa.",
            )

    @company_info_delete_schema
    def destroy(self, request, *args, **kwargs):
        """
        Desactiva lógicamente la empresa.
        """
        company = self.get_queryset().filter(pk=kwargs["pk"]).first()
        if not company:
            return self.error_response(
                message="Empresa no encontrada.",
                code="NOT_FOUND",
                status_code=status.HTTP_404_NOT_FOUND,
            )

        try:
            CompanyInfoService.deactivate_company_info(company)
            return self.success_response(
                message="Información de empresa desactivada correctamente.",
                code="COMPANY_INFO_DELETED",
                status_code=status.HTTP_200_OK,
            )
        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible desactivar la empresa.",
            )

    @company_info_upload_logo_schema
    @action(
        detail=True,
        methods=["post"],
        url_path="upload-logo",
        parser_classes=[MultiPartParser],
    )
    def upload_logo(self, request, pk=None):
        """
        Sube o actualiza el logo de la empresa.
        """
        company = self.get_queryset().filter(pk=pk).first()
        if not company:
            return self.error_response(
                message="Empresa no encontrada.",
                code="NOT_FOUND",
                status_code=status.HTTP_404_NOT_FOUND,
            )

        logo_file = request.FILES.get("logo")
        if not logo_file:
            return self.error_response(
                message="No se proporcionó ningún archivo de logo.",
                code="VALIDATION_ERROR",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        try:
            company = CompanyInfoService.update_logo(company, logo_file)
            response_serializer = CompanyInfoSerializer(
                company, context={"request": request}
            )
            return self.success_response(
                message="Logo actualizado correctamente.",
                code="COMPANY_INFO_LOGO_UPDATED",
                data=response_serializer.data,
                status_code=status.HTTP_200_OK,
            )
        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible actualizar el logo.",
            )
        except Exception as e:
            import logging

            logging.getLogger(__name__).error(
                f"Error al subir el logo: {e}", exc_info=True
            )
            return self.error_response(
                message="Error interno del servidor al procesar el logo.",
                code="INTERNAL_SERVER_ERROR",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    @company_info_remove_logo_schema
    @action(detail=True, methods=["delete"], url_path="remove-logo")
    def remove_logo(self, request, pk=None):
        """
        Elimina el logo de la empresa.
        """
        company = self.get_queryset().filter(pk=pk).first()
        if not company:
            return self.error_response(
                message="Empresa no encontrada.",
                code="NOT_FOUND",
                status_code=status.HTTP_404_NOT_FOUND,
            )

        try:
            company = CompanyInfoService.remove_logo(company)
            response_serializer = CompanyInfoSerializer(
                company, context={"request": request}
            )
            return self.success_response(
                message="Logo eliminado correctamente.",
                code="COMPANY_INFO_LOGO_REMOVED",
                data=response_serializer.data,
                status_code=status.HTTP_200_OK,
            )
        except Exception as e:
            import logging

            logging.getLogger(__name__).error(
                f"Error al eliminar el logo: {e}", exc_info=True
            )
            return self.error_response(
                message="Error interno del servidor al procesar la eliminación del logo.",
                code="INTERNAL_SERVER_ERROR",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

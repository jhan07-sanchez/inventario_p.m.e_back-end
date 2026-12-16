from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.views import APIView

from apps.core.services.sidebar_counters_service import SidebarCountersService
from apps.core.tenant import resolve_authorized_company_id
from apps.core.utils.api_response import ApiResponse
from apps.users.permissions import IsAuthenticatedAndActive


class SidebarCountersView(APIView):
    """
    Endpoint ligero de contadores dinámicos para badges del sidebar,
    aislado por empresa y cacheado con TTL de 60 segundos.
    """

    permission_classes = [IsAuthenticatedAndActive]

    @extend_schema(
        tags=["System"],
        summary="Contadores dinámicos del sidebar",
        description=(
            "Retorna contadores operativos de la empresa activa: cartera pendiente, "
            "cuentas por pagar pendientes, compras por recibir, stock bajo y documentos vencidos."
        ),
        responses={200: OpenApiTypes.OBJECT},
    )
    def get(self, request):
        company_id = resolve_authorized_company_id(request)
        if company_id is None:
            return ApiResponse.error(
                message="Se requiere una empresa activa para consultar contadores del sidebar.",
                code="COMPANY_REQUIRED",
                status_code=status.HTTP_403_FORBIDDEN,
            )

        counters = SidebarCountersService.get_authorized_counters(
            request.user,
            company_id=company_id,
        )
        return ApiResponse.success(
            message="Contadores del sidebar obtenidos correctamente.",
            code="SIDEBAR_COUNTERS_FETCHED",
            data=counters,
            status_code=status.HTTP_200_OK,
        )

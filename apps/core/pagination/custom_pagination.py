from rest_framework.pagination import PageNumberPagination

from apps.core.utils.api_response import ApiResponse


class CustomPagination(PageNumberPagination):
    """
    Paginación personalizada para toda la API.

    Todas las respuestas paginadas mantienen el mismo
    formato utilizado por ApiResponse y respetan el parámetro
    empresarial ``ITEMS_PER_PAGE`` cuando no se indica ``page_size``.
    """

    page_size = 10

    page_size_query_param = "page_size"

    max_page_size = 100

    def get_page_size(self, request):
        if (
            self.page_size_query_param
            and self.page_size_query_param in request.query_params
        ):
            return super().get_page_size(request)

        try:
            from apps.configuration.services.company_parameter_service import (
                CompanyParameterService,
            )
            from apps.core.tenant import resolve_authorized_company_id

            company_id = None
            user = getattr(request, "user", None)
            if user and getattr(user, "is_authenticated", False):
                company_id = resolve_authorized_company_id(
                    request, allow_query_match_check=False
                )
            configured_size = CompanyParameterService.get_typed_value(
                "ITEMS_PER_PAGE",
                company_id=company_id,
                default=self.page_size,
            )
            parsed = int(configured_size)
            if parsed > 0:
                return min(parsed, self.max_page_size)
        except Exception:
            pass

        return self.page_size

    def get_paginated_response(self, data):
        """
        Retorna una respuesta paginada con el formato
        estándar de la API.
        """

        return ApiResponse.success(
            message="Datos obtenidos correctamente.",
            data={
                "count": self.page.paginator.count,
                "next": self.get_next_link(),
                "previous": self.get_previous_link(),
                "page": self.page.number,
                "total_pages": self.page.paginator.num_pages,
                "page_size": self.get_page_size(self.request),
                "results": data,
            },
        )

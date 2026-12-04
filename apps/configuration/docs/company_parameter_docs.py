from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import (
    OpenApiExample,
    OpenApiParameter,
    OpenApiResponse,
    extend_schema,
)

from apps.configuration.serializers.company_parameter_serializer import (
    CompanyParameterBulkSerializer,
    CompanyParameterCreateSerializer,
    CompanyParameterSerializer,
    CompanyParameterUpdateSerializer,
)
from apps.core.docs.api_response_schema import build_api_response_schema
from apps.core.docs.error_schemas import (
    ApiErrorResponseSerializer,
    ValidationErrorResponseSerializer,
)

# ──────────────────────────────────────────────────────────────────────────────
# Parámetros de paginación reutilizables
# ──────────────────────────────────────────────────────────────────────────────

pagination_parameters = [
    OpenApiParameter(
        name="page",
        type=OpenApiTypes.INT,
        location=OpenApiParameter.QUERY,
        description="Número de página para la paginación.",
        required=False,
    ),
    OpenApiParameter(
        name="page_size",
        type=OpenApiTypes.INT,
        location=OpenApiParameter.QUERY,
        description="Cantidad de resultados por página.",
        required=False,
    ),
]

# ──────────────────────────────────────────────────────────────────────────────
# Schemas para CompanyParameterViewSet
# ──────────────────────────────────────────────────────────────────────────────

company_parameter_list_schema = extend_schema(
    tags=["Company Configuration"],
    summary="Listar Parámetros de Empresa",
    description=(
        "Obtiene una lista paginada de los parámetros configurados "
        "para la empresa activa del contexto multi-tenant."
    ),
    parameters=pagination_parameters
    + [
        OpenApiParameter(
            name="category",
            type=OpenApiTypes.STR,
            location=OpenApiParameter.QUERY,
            description="Filtro por categoría funcional (FISCAL, MONETARY, INVENTORY, etc.).",
            required=False,
        ),
    ],
    responses={
        200: OpenApiResponse(
            response=build_api_response_schema(
                name="CompanyParameterListApiResponse",
                data_serializer=CompanyParameterSerializer,
                is_list=True,
            ),
            description="Parámetros de empresa obtenidos correctamente.",
        ),
        401: OpenApiResponse(response=ApiErrorResponseSerializer),
        403: OpenApiResponse(response=ApiErrorResponseSerializer),
    },
)

company_parameter_detail_schema = extend_schema(
    tags=["Company Configuration"],
    summary="Obtener Parámetro de Empresa",
    description="Obtiene el detalle de un parámetro empresarial por su ID.",
    parameters=[
        OpenApiParameter(
            name="id",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.PATH,
            description="Identificador único del parámetro de empresa.",
            required=True,
        )
    ],
    responses={
        200: OpenApiResponse(
            response=build_api_response_schema(
                name="CompanyParameterDetailApiResponse",
                data_serializer=CompanyParameterSerializer,
            ),
        ),
        401: OpenApiResponse(response=ApiErrorResponseSerializer),
        403: OpenApiResponse(response=ApiErrorResponseSerializer),
        404: OpenApiResponse(response=ApiErrorResponseSerializer),
    },
)

company_parameter_create_schema = extend_schema(
    tags=["Company Configuration"],
    summary="Crear Parámetro de Empresa",
    description="Registra una personalización de parámetro específica para la empresa activa.",
    request=CompanyParameterCreateSerializer,
    responses={
        201: OpenApiResponse(
            response=build_api_response_schema(
                name="CompanyParameterCreateApiResponse",
                data_serializer=CompanyParameterSerializer,
            ),
        ),
        400: OpenApiResponse(response=ValidationErrorResponseSerializer),
        401: OpenApiResponse(response=ApiErrorResponseSerializer),
        403: OpenApiResponse(response=ApiErrorResponseSerializer),
    },
    examples=[
        OpenApiExample(
            "Crear Parámetro (IVA Empresa)",
            request_only=True,
            value={
                "key": "DEFAULT_TAX_RATE",
                "value": "12",
                "data_type": "DECIMAL",
                "category": "FISCAL",
                "description": "Tasa de IVA personalizada para esta empresa.",
            },
        )
    ],
)

company_parameter_update_schema = extend_schema(
    tags=["Company Configuration"],
    summary="Actualizar Parámetro de Empresa",
    description="Actualiza completamente un parámetro empresarial existente.",
    parameters=[
        OpenApiParameter(
            name="id",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.PATH,
            required=True,
        )
    ],
    request=CompanyParameterUpdateSerializer,
    responses={
        200: OpenApiResponse(
            response=build_api_response_schema(
                name="CompanyParameterUpdateApiResponse",
                data_serializer=CompanyParameterSerializer,
            ),
        ),
        400: OpenApiResponse(response=ValidationErrorResponseSerializer),
        401: OpenApiResponse(response=ApiErrorResponseSerializer),
        403: OpenApiResponse(response=ApiErrorResponseSerializer),
        404: OpenApiResponse(response=ApiErrorResponseSerializer),
    },
)

company_parameter_partial_update_schema = extend_schema(
    tags=["Company Configuration"],
    summary="Actualizar Parcialmente Parámetro de Empresa",
    description="Actualiza de forma parcial un parámetro empresarial existente.",
    parameters=[
        OpenApiParameter(
            name="id",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.PATH,
            required=True,
        )
    ],
    request=CompanyParameterUpdateSerializer,
    responses={
        200: OpenApiResponse(
            response=build_api_response_schema(
                name="CompanyParameterPartialUpdateApiResponse",
                data_serializer=CompanyParameterSerializer,
            ),
        ),
        400: OpenApiResponse(response=ValidationErrorResponseSerializer),
        401: OpenApiResponse(response=ApiErrorResponseSerializer),
        403: OpenApiResponse(response=ApiErrorResponseSerializer),
        404: OpenApiResponse(response=ApiErrorResponseSerializer),
    },
)

company_parameter_delete_schema = extend_schema(
    tags=["Company Configuration"],
    summary="Desactivar Parámetro de Empresa",
    description=(
        "Realiza un borrado lógico del parámetro personalizado. "
        "La empresa retomará el valor heredado de la configuración global."
    ),
    parameters=[
        OpenApiParameter(
            name="id",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.PATH,
            required=True,
        )
    ],
    responses={
        200: OpenApiResponse(
            response=build_api_response_schema(
                name="CompanyParameterDeleteApiResponse"
            ),
        ),
        401: OpenApiResponse(response=ApiErrorResponseSerializer),
        403: OpenApiResponse(response=ApiErrorResponseSerializer),
        404: OpenApiResponse(response=ApiErrorResponseSerializer),
    },
)

company_parameter_restore_schema = extend_schema(
    tags=["Company Configuration"],
    summary="Restaurar Parámetro de Empresa",
    description="Restaura un parámetro empresarial previamente desactivado.",
    parameters=[
        OpenApiParameter(
            name="id",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.PATH,
            required=True,
        )
    ],
    responses={
        200: OpenApiResponse(
            response=build_api_response_schema(
                name="CompanyParameterRestoreApiResponse",
                data_serializer=CompanyParameterSerializer,
            ),
        ),
        401: OpenApiResponse(response=ApiErrorResponseSerializer),
        403: OpenApiResponse(response=ApiErrorResponseSerializer),
        404: OpenApiResponse(response=ApiErrorResponseSerializer),
    },
)

company_parameter_summary_schema = extend_schema(
    tags=["Company Configuration"],
    summary="Resumen de Configuración Empresarial",
    description=(
        "Retorna la configuración completa y categorizada para la empresa activa. "
        "Incluye todos los parámetros del catálogo con indicación de si son "
        "personalizados o heredados del nivel global/predeterminado."
    ),
    responses={
        200: OpenApiResponse(
            response=build_api_response_schema(
                name="CompanyConfigurationSummaryApiResponse",
            ),
            description="Resumen de configuración empresarial obtenido exitosamente.",
        ),
        401: OpenApiResponse(response=ApiErrorResponseSerializer),
        403: OpenApiResponse(response=ApiErrorResponseSerializer),
    },
)

company_parameter_operational_schema = extend_schema(
    tags=["Company Configuration"],
    summary="Parámetros Operativos de la Empresa",
    description=(
        "Retorna los parámetros operativos no sensibles de la empresa activa "
        "(por ejemplo, ALLOW_NEGATIVE_STOCK, moneda y reglas comerciales) "
        "para uso en módulos transaccionales como POS, ventas e inventario."
    ),
    responses={
        200: OpenApiResponse(
            response=build_api_response_schema(
                name="CompanyOperationalParametersApiResponse",
            ),
            description="Parámetros operativos obtenidos exitosamente.",
        ),
        400: OpenApiResponse(response=ApiErrorResponseSerializer),
        401: OpenApiResponse(response=ApiErrorResponseSerializer),
    },
)

company_parameter_catalog_schema = extend_schema(
    tags=["Company Configuration"],
    summary="Catálogo de Parámetros Empresariales",
    description=(
        "Retorna el catálogo completo de parámetros configurables para empresas, "
        "con metadatos de tipo de entrada, opciones, rangos y categorías."
    ),
    responses={
        200: OpenApiResponse(
            response=build_api_response_schema(
                name="CompanyParameterCatalogApiResponse",
            ),
            description="Catálogo de parámetros empresariales obtenido exitosamente.",
        ),
        401: OpenApiResponse(response=ApiErrorResponseSerializer),
        403: OpenApiResponse(response=ApiErrorResponseSerializer),
    },
)

company_parameter_bulk_save_schema = extend_schema(
    tags=["Company Configuration"],
    summary="Guardado Masivo de Parámetros",
    description=(
        "Guarda o actualiza múltiples parámetros de la empresa activa "
        "en una sola transacción atómica."
    ),
    request=CompanyParameterBulkSerializer,
    responses={
        200: OpenApiResponse(
            response=build_api_response_schema(
                name="CompanyParameterBulkSaveApiResponse",
                data_serializer=CompanyParameterSerializer,
                is_list=True,
            ),
            description="Parámetros guardados masivamente con éxito.",
        ),
        400: OpenApiResponse(response=ValidationErrorResponseSerializer),
        401: OpenApiResponse(response=ApiErrorResponseSerializer),
        403: OpenApiResponse(response=ApiErrorResponseSerializer),
    },
    examples=[
        OpenApiExample(
            "Guardado Masivo (Fiscal)",
            request_only=True,
            value={
                "items": [
                    {
                        "key": "DEFAULT_TAX_RATE",
                        "value": "12",
                        "data_type": "DECIMAL",
                        "category": "FISCAL",
                    },
                    {
                        "key": "TAX_NAME",
                        "value": "IVA",
                        "data_type": "STRING",
                        "category": "FISCAL",
                    },
                ]
            },
        )
    ],
)

company_parameter_reset_schema = extend_schema(
    tags=["Company Configuration"],
    summary="Restablecer Parámetro al Valor Predeterminado",
    description=(
        "Restablece un parámetro personalizado al valor global o predeterminado. "
        "Desactiva lógicamente la personalización de la empresa."
    ),
    parameters=[
        OpenApiParameter(
            name="id",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.PATH,
            required=True,
        )
    ],
    responses={
        200: OpenApiResponse(
            response=build_api_response_schema(
                name="CompanyParameterResetApiResponse",
            ),
            description="Parámetro restablecido al valor predeterminado.",
        ),
        401: OpenApiResponse(response=ApiErrorResponseSerializer),
        403: OpenApiResponse(response=ApiErrorResponseSerializer),
        404: OpenApiResponse(response=ApiErrorResponseSerializer),
    },
)

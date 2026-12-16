from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema

from apps.core.docs.api_response_schema import build_api_response_schema
from apps.core.docs.error_schemas import (
    ApiErrorResponseSerializer,
    ValidationErrorResponseSerializer,
)
from apps.invoices.serializers import (
    CreditNoteCreateSerializer,
    DebitNoteCreateSerializer,
    InvoiceCreateSerializer,  # Asegúrate de importar el de creación si lo usas en request
    InvoiceListSerializer,
    InvoiceRetrieveSerializer,
    InvoiceUpdateSerializer,  # Asegúrate de importar el de actualización si lo usas en request
)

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
        description="Cantidad de facturas por página.",
        required=False,
    ),
    OpenApiParameter(
        name="document_type",
        type=OpenApiTypes.STR,
        location=OpenApiParameter.QUERY,
        description="Filtrar por tipo de documento (e.g., PURCHASE_INVOICE).",
        required=False,
    ),
    OpenApiParameter(
        name="status",
        type=OpenApiTypes.STR,
        location=OpenApiParameter.QUERY,
        description="Filtrar por estado (DRAFT, ISSUED, CANCELLED).",
        required=False,
    ),
    OpenApiParameter(
        name="is_active",
        type=OpenApiTypes.BOOL,
        location=OpenApiParameter.QUERY,
        description="Filtrar por estado activo/inactivo.",
        required=False,
    ),
    OpenApiParameter(
        name="invoice_number",
        type=OpenApiTypes.STR,
        location=OpenApiParameter.QUERY,
        description="Filtrar por número de factura.",
        required=False,
    ),
    OpenApiParameter(
        name="purchase",
        type=OpenApiTypes.INT,
        location=OpenApiParameter.QUERY,
        description="Filtrar por identificador de la compra asociada.",
        required=False,
    ),
    OpenApiParameter(
        name="sale",
        type=OpenApiTypes.INT,
        location=OpenApiParameter.QUERY,
        description="Filtrar por identificador de la venta asociada.",
        required=False,
    ),
    OpenApiParameter(
        name="origin_invoice",
        type=OpenApiTypes.INT,
        location=OpenApiParameter.QUERY,
        description="Filtrar Notas Crédito / Débito por documento de origen.",
        required=False,
    ),
]


invoice_list_schema = extend_schema(
    tags=["Invoices"],
    summary="Listar facturas",
    description=(
        "Obtiene el listado paginado de todas las facturas en el sistema, "
        "incluyendo su compra o venta de origen y opciones de filtrado por "
        "tipo, estado, número y origen."
    ),
    parameters=pagination_parameters,
    responses={
        200: OpenApiResponse(
            response=build_api_response_schema(
                name="InvoiceListResponse",
                data_serializer=InvoiceListSerializer,
                is_list=True,
            ),
            description="Listado de facturas obtenido correctamente.",
        ),
        401: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="Token inválido, expirado o usuario no autenticado.",
        ),
        403: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="El usuario no tiene permiso para consultar facturas.",
        ),
    },
)


invoice_retrieve_schema = extend_schema(
    tags=["Invoices"],
    summary="Obtener factura",
    description="Obtiene toda la información detallada de una factura específica por su ID.",
    parameters=[
        OpenApiParameter(
            name="id",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.PATH,
            description="Identificador único de la factura.",
            required=True,
        ),
    ],
    responses={
        200: OpenApiResponse(
            response=build_api_response_schema(
                name="InvoiceRetrieveResponse",
                data_serializer=InvoiceRetrieveSerializer,
            ),
            description="Factura obtenida correctamente.",
        ),
        401: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="Token inválido, expirado o usuario no autenticado.",
        ),
        403: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="El usuario no tiene permiso para consultar facturas.",
        ),
        404: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="Factura no encontrada.",
        ),
    },
)


invoice_create_schema = extend_schema(
    tags=["Invoices"],
    summary="Crear factura",
    description=(
        "Crea una nueva factura en estado Borrador (DRAFT) junto con sus ítems."
    ),
    request=InvoiceCreateSerializer,  # Añadido para que la documentación refleje el body de creación
    responses={
        201: OpenApiResponse(
            response=build_api_response_schema(
                name="InvoiceCreateResponse",
                data_serializer=InvoiceRetrieveSerializer,
            ),
            description="Factura creada exitosamente.",
        ),
        400: OpenApiResponse(
            response=ValidationErrorResponseSerializer,
            description="Error de validación o regla de negocio.",
        ),
        401: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="Token inválido, expirado o usuario no autenticado.",
        ),
        403: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="El usuario no tiene permiso para crear facturas.",
        ),
    },
)


invoice_put_schema = extend_schema(
    tags=["Invoices"],
    summary="Actualizar factura",
    description=(
        "Actualiza completamente la información de la cabecera de la factura. "
        "Solo es posible si la factura está en estado DRAFT."
    ),
    parameters=[
        OpenApiParameter(
            name="id",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.PATH,
            description="Identificador único de la factura a actualizar.",
            required=True,
        ),
    ],
    request=InvoiceUpdateSerializer,  # Añadido para documentar el body de actualización
    responses={
        200: OpenApiResponse(
            response=build_api_response_schema(
                name="InvoicePutResponse",
                data_serializer=InvoiceRetrieveSerializer,
            ),
            description="Factura actualizada correctamente.",
        ),
        400: OpenApiResponse(
            response=ValidationErrorResponseSerializer,
            description="Error de validación o regla de negocio.",
        ),
        401: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="Token inválido, expirado o usuario no autenticado.",
        ),
        403: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="El usuario no tiene permiso para actualizar facturas.",
        ),
        404: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="Factura no encontrada.",
        ),
    },
)


invoice_patch_schema = extend_schema(
    tags=["Invoices"],
    summary="Actualizar parcialmente factura",
    description=(
        "Actualiza parcialmente la información de la cabecera de la factura. "
        "Solo es posible si la factura está en estado DRAFT."
    ),
    parameters=[
        OpenApiParameter(
            name="id",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.PATH,
            description="Identificador único de la factura a actualizar.",
            required=True,
        ),
    ],
    request=InvoiceUpdateSerializer,
    responses={
        200: OpenApiResponse(
            response=build_api_response_schema(
                name="InvoicePatchResponse",
                data_serializer=InvoiceRetrieveSerializer,
            ),
            description="Factura actualizada correctamente.",
        ),
        400: OpenApiResponse(
            response=ValidationErrorResponseSerializer,
            description="Error de validación o regla de negocio.",
        ),
        401: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="Token inválido, expirado o usuario no autenticado.",
        ),
        403: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="El usuario no tiene permiso para actualizar facturas.",
        ),
        404: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="Factura no encontrada.",
        ),
    },
)


invoice_issue_schema = extend_schema(
    tags=["Invoices"],
    summary="Emitir factura",
    description=(
        "Cambia el estado de una factura de Borrador (DRAFT) a Emitida (ISSUED)."
    ),
    parameters=[
        OpenApiParameter(
            name="id",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.PATH,
            description="ID único de la factura a emitir.",
            required=True,
        ),
    ],
    responses={
        200: OpenApiResponse(
            response=build_api_response_schema(
                name="InvoiceIssueResponse",
                data_serializer=InvoiceRetrieveSerializer,
            ),
            description="Factura emitida correctamente.",
        ),
        400: OpenApiResponse(
            response=ValidationErrorResponseSerializer,
            description="No se pudo emitir la factura.",
        ),
        401: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="Token inválido, expirado o usuario no autenticado.",
        ),
        403: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="El usuario no tiene permiso para emitir facturas.",
        ),
        404: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="Factura no encontrada.",
        ),
    },
)


invoice_cancel_schema = extend_schema(
    tags=["Invoices"],
    summary="Anular factura",
    description="Cambia el estado de la factura a Anulada (CANCELLED).",
    parameters=[
        OpenApiParameter(
            name="id",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.PATH,
            description="ID único de la factura a anular.",
            required=True,
        ),
    ],
    responses={
        200: OpenApiResponse(
            response=build_api_response_schema(
                name="InvoiceCancelResponse",
                data_serializer=InvoiceRetrieveSerializer,
            ),
            description="Factura anulada correctamente.",
        ),
        400: OpenApiResponse(
            response=ValidationErrorResponseSerializer,
            description="No se pudo anular la factura.",
        ),
        401: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="Token inválido, expirado o usuario no autenticado.",
        ),
        403: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="El usuario no tiene permiso para anular facturas.",
        ),
        404: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="Factura no encontrada.",
        ),
    },
)


invoice_delete_schema = extend_schema(
    tags=["Invoices"],
    summary="Desactivar factura",
    description="Realiza un borrado lógico de la factura, desactivándola.",
    parameters=[
        OpenApiParameter(
            name="id",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.PATH,
            description="ID de la factura a desactivar.",
            required=True,
        ),
    ],
    responses={
        200: OpenApiResponse(
            response=build_api_response_schema(
                name="InvoiceDeleteResponse",
            ),
            description="Factura desactivada correctamente.",
        ),
        400: OpenApiResponse(
            response=ValidationErrorResponseSerializer,
            description="No fue posible desactivar la factura.",
        ),
        401: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="Token inválido, expirado o usuario no autenticado.",
        ),
        403: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="El usuario no tiene permiso para eliminar facturas.",
        ),
        404: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="Factura no encontrada.",
        ),
    },
)

invoice_restore_schema = extend_schema(
    tags=["Invoices"],
    summary="Restaurar Factura",
    description="Restaura una factura desactivada lógicamente.",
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
            response=build_api_response_schema(name="InvoiceRestoreApiResponse"),
            description="Factura restaurada correctamente.",
        ),
        400: OpenApiResponse(response=ValidationErrorResponseSerializer),
        401: OpenApiResponse(response=ApiErrorResponseSerializer),
        403: OpenApiResponse(response=ApiErrorResponseSerializer),
        404: OpenApiResponse(response=ApiErrorResponseSerializer),
    },
)

invoice_credit_note_schema = extend_schema(
    tags=["Invoices"],
    summary="Emitir Nota Crédito",
    description=(
        "Emite una Nota Crédito interna vinculada a una factura/ticket emitido. "
        "Valida cantidades disponibles, aislamiento multiempresa, reingreso opcional "
        "a inventario y ajuste o reembolso financiero idempotente."
    ),
    request=CreditNoteCreateSerializer,
    responses={
        201: OpenApiResponse(
            response=build_api_response_schema(
                name="CreditNoteCreateResponse",
                data_serializer=InvoiceRetrieveSerializer,
            ),
            description="Nota Crédito emitida correctamente.",
        ),
        400: OpenApiResponse(response=ValidationErrorResponseSerializer),
        401: OpenApiResponse(response=ApiErrorResponseSerializer),
        403: OpenApiResponse(response=ApiErrorResponseSerializer),
    },
)

invoice_debit_note_schema = extend_schema(
    tags=["Invoices"],
    summary="Emitir Nota Débito",
    description=(
        "Emite una Nota Débito interna vinculada a una factura/ticket emitido "
        "incrementando formalmente el valor de la obligación."
    ),
    request=DebitNoteCreateSerializer,
    responses={
        201: OpenApiResponse(
            response=build_api_response_schema(
                name="DebitNoteCreateResponse",
                data_serializer=InvoiceRetrieveSerializer,
            ),
            description="Nota Débito emitida correctamente.",
        ),
        400: OpenApiResponse(response=ValidationErrorResponseSerializer),
        401: OpenApiResponse(response=ApiErrorResponseSerializer),
        403: OpenApiResponse(response=ApiErrorResponseSerializer),
    },
)

invoice_adjustment_summary_schema = extend_schema(
    tags=["Invoices"],
    summary="Resumen de ajustes y cantidades devolvibles",
    description=(
        "Retorna el detalle de Notas Crédito, Notas Débito, saldo efectivo "
        "y cantidades disponibles para devolución por producto sobre una factura."
    ),
    responses={200: OpenApiTypes.OBJECT},
)

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import (
    OpenApiExample,
    OpenApiParameter,
    OpenApiResponse,
    extend_schema,
)

from apps.core.docs.api_response_schema import build_api_response_schema
from apps.core.docs.error_schemas import (
    ApiErrorResponseSerializer,
    ValidationErrorResponseSerializer,
)
from apps.sales.serializers.sale_serializer import (
    SaleCancelSerializer,
    SaleCreateSerializer,
    SaleListSerializer,
    SalePaymentReverseSerializer,
    SalePaySerializer,
    SaleRetrieveSerializer,
    SaleUpdateSerializer,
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
        description="Cantidad de resultados por página.",
        required=False,
    ),
    OpenApiParameter(
        name="customer_id",
        type=OpenApiTypes.INT,
        location=OpenApiParameter.QUERY,
        description="Filtrar por identificador del cliente.",
        required=False,
    ),
    OpenApiParameter(
        name="status",
        type=OpenApiTypes.STR,
        location=OpenApiParameter.QUERY,
        description="Filtrar por estado de la venta (PENDING, COMPLETED, CANCELLED).",
        required=False,
    ),
    OpenApiParameter(
        name="invoice_number",
        type=OpenApiTypes.STR,
        location=OpenApiParameter.QUERY,
        description="Filtrar por número de factura asociada.",
        required=False,
    ),
    OpenApiParameter(
        name="invoice_status",
        type=OpenApiTypes.STR,
        location=OpenApiParameter.QUERY,
        description="Filtrar por estado de la factura asociada.",
        required=False,
    ),
    OpenApiParameter(
        name="is_active",
        type=OpenApiTypes.BOOL,
        location=OpenApiParameter.QUERY,
        description="Filtrar por ventas activas o inactivas.",
        required=False,
    ),
]

sale_list_schema = extend_schema(
    tags=["Sales"],
    summary="Listar Ventas",
    description=(
        "Obtiene una lista paginada de ventas registradas en el sistema. "
        "Cada venta incluye el resumen de sus facturas asociadas."
    ),
    parameters=pagination_parameters,
    responses={
        200: OpenApiResponse(
            response=build_api_response_schema(
                name="SaleListApiResponse",
                data_serializer=SaleListSerializer,
                is_list=True,
            ),
            description="Ventas obtenidas correctamente.",
        ),
        401: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="Token inválido, expirado o usuario no autenticado.",
        ),
        403: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="El usuario no tiene permiso para consultar ventas.",
        ),
    },
)

sale_detail_schema = extend_schema(
    tags=["Sales"],
    summary="Obtener Venta",
    description=(
        "Obtiene los detalles completos de una venta por su ID, incluyendo "
        "sus líneas de detalle y el resumen de sus facturas asociadas."
    ),
    parameters=[
        OpenApiParameter(
            name="id",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.PATH,
            description="Identificador único de la venta.",
            required=True,
        )
    ],
    responses={
        200: OpenApiResponse(
            response=build_api_response_schema(
                name="SaleDetailApiResponse",
                data_serializer=SaleRetrieveSerializer,
            ),
            description="Venta obtenida correctamente.",
        ),
        401: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="Token inválido, expirado o usuario no autenticado.",
        ),
        403: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="El usuario no tiene permiso para consultar ventas.",
        ),
        404: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="Venta no encontrada.",
        ),
    },
)

sale_create_schema = extend_schema(
    tags=["Sales"],
    summary="Crear Venta",
    description=(
        "Crea una nueva venta en estado PENDING junto con sus detalles. "
        "Los montos se calculan automáticamente."
    ),
    request=SaleCreateSerializer,
    responses={
        201: OpenApiResponse(
            response=build_api_response_schema(
                name="SaleCreateApiResponse",
                data_serializer=SaleRetrieveSerializer,
            ),
            description="Venta creada correctamente.",
        ),
        400: OpenApiResponse(
            response=ValidationErrorResponseSerializer,
            description="Los datos enviados no son válidos.",
        ),
        401: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="Token inválido, expirado o usuario no autenticado.",
        ),
        403: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="El usuario no tiene permiso para crear ventas.",
        ),
    },
    examples=[
        OpenApiExample(
            "Crear Venta",
            request_only=True,
            value={
                "customer_id": 1,
                "payment_method": "CASH",
                "discount": "0.00",
                "tax": "0.00",
                "notes": "Venta inicial.",
                "details": [
                    {
                        "product_id": 10,
                        "quantity": "2.00",
                        "unit_price": "12500.00",
                        "discount": "0.00",
                    }
                ],
            },
        )
    ],
)

sale_update_schema = extend_schema(
    tags=["Sales"],
    summary="Actualizar Venta",
    description="Permite actualizar completamente una venta que se encuentre en estado PENDING.",
    parameters=[
        OpenApiParameter(
            name="id",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.PATH,
            description="Identificador único de la venta a actualizar.",
            required=True,
        )
    ],
    request=SaleUpdateSerializer,
    responses={
        200: OpenApiResponse(
            response=build_api_response_schema(
                name="SaleUpdateApiResponse",
                data_serializer=SaleRetrieveSerializer,
            ),
            description="Venta actualizada correctamente.",
        ),
        400: OpenApiResponse(
            response=ValidationErrorResponseSerializer,
            description="Los datos enviados no son válidos o la venta no está en estado PENDING.",
        ),
        401: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="Token inválido, expirado o usuario no autenticado.",
        ),
        403: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="El usuario no tiene permiso para actualizar ventas.",
        ),
        404: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="Venta no encontrada.",
        ),
    },
)

sale_partial_update_schema = extend_schema(
    tags=["Sales"],
    summary="Actualizar parcialmente venta",
    description="Permite actualizar de forma parcial los campos de una venta en estado PENDING.",
    parameters=[
        OpenApiParameter(
            name="id",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.PATH,
            description="Identificador único de la venta a actualizar parcialmente.",
            required=True,
        )
    ],
    request=SaleUpdateSerializer,
    responses={
        200: OpenApiResponse(
            response=build_api_response_schema(
                name="SalePartialUpdateApiResponse",
                data_serializer=SaleRetrieveSerializer,
            ),
            description="Venta actualizada correctamente.",
        ),
        400: OpenApiResponse(
            response=ValidationErrorResponseSerializer,
            description="Datos no válidos.",
        ),
        401: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="Token inválido, expirado o usuario no autenticado.",
        ),
        403: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="El usuario no tiene permiso para actualizar ventas.",
        ),
        404: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="Venta no encontrada.",
        ),
    },
)

sale_delete_schema = extend_schema(
    tags=["Sales"],
    summary="Desactivar Venta",
    description="Realiza un borrado lógico de la venta, desactivándola.",
    parameters=[
        OpenApiParameter(
            name="id",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.PATH,
            description="Identificador único de la venta a desactivar.",
            required=True,
        )
    ],
    responses={
        200: OpenApiResponse(
            response=build_api_response_schema(name="SaleDeleteApiResponse"),
            description="Venta desactivada correctamente.",
        ),
        400: OpenApiResponse(
            response=ValidationErrorResponseSerializer,
            description="No fue posible desactivar la venta.",
        ),
        401: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="Token inválido, expirado o usuario no autenticado.",
        ),
        403: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="El usuario no tiene permiso para desactivar ventas.",
        ),
        404: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="Venta no encontrada.",
        ),
    },
)

sale_restore_schema = extend_schema(
    tags=["Sales"],
    summary="Restaurar Venta",
    description="Restaura una venta desactivada lógicamente.",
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
                name="SaleRestoreApiResponse",
            ),
            description="Venta restaurada correctamente.",
        ),
        400: OpenApiResponse(response=ValidationErrorResponseSerializer),
        401: OpenApiResponse(response=ApiErrorResponseSerializer),
        403: OpenApiResponse(response=ApiErrorResponseSerializer),
        404: OpenApiResponse(response=ApiErrorResponseSerializer),
    },
)

sale_complete_schema = extend_schema(
    tags=["Sales"],
    summary="Completar Venta",
    description="Transita una venta de PENDING a COMPLETED y descuenta los productos del inventario.",
    parameters=[
        OpenApiParameter(
            name="id",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.PATH,
            description="Identificador único de la venta a completar.",
            required=True,
        )
    ],
    responses={
        200: OpenApiResponse(
            response=build_api_response_schema(name="SaleCompleteApiResponse"),
            description="Venta completada y stock actualizado con éxito.",
        ),
        400: OpenApiResponse(
            response=ValidationErrorResponseSerializer,
            description="La venta no puede ser completada en su estado actual.",
        ),
        401: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="Token inválido, expirado o usuario no autenticado.",
        ),
        403: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="El usuario no tiene permiso para completar ventas.",
        ),
        404: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="Venta no encontrada.",
        ),
    },
)

sale_cancel_schema = extend_schema(
    tags=["Sales"],
    summary="Anular Venta",
    description=(
        "Anula una venta exigiendo motivo obligatorio (>= 5 caracteres). "
        "Para ventas completadas requiere permiso sales.cancel y coordina "
        "devolución de inventario, anulación documental y reverso financiero."
    ),
    request=SaleCancelSerializer,
    parameters=[
        OpenApiParameter(
            name="id",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.PATH,
            description="Identificador único de la venta a cancelar.",
            required=True,
        )
    ],
    responses={
        200: OpenApiResponse(
            response=build_api_response_schema(name="SaleCancelApiResponse"),
            description="Venta cancelada con éxito.",
        ),
        400: OpenApiResponse(
            response=ValidationErrorResponseSerializer,
            description="La venta no se puede cancelar o falta motivo.",
        ),
        401: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="Token inválido, expirado o usuario no autenticado.",
        ),
        403: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="El usuario no tiene permiso para cancelar ventas.",
        ),
        404: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="Venta no encontrada.",
        ),
    },
)

sale_pay_schema = extend_schema(
    tags=["Sales"],
    summary="Registrar Abono / Recaudo de Venta (Cartera)",
    description=(
        "Registra un abono parcial o total a una venta completada (ej. ventas a crédito), "
        "impactando pagos, caja abierta (si es efectivo) y tesorería."
    ),
    parameters=[
        OpenApiParameter(
            name="id",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.PATH,
            description="Identificador único de la venta.",
            required=True,
        )
    ],
    request=SalePaySerializer,
    responses={201: OpenApiTypes.OBJECT},
)

sale_payments_schema = extend_schema(
    tags=["Sales"],
    summary="Consultar Historial y Saldo de Pagos de Venta",
    parameters=[
        OpenApiParameter(
            name="id",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.PATH,
            description="Identificador único de la venta.",
            required=True,
        )
    ],
    responses={200: OpenApiTypes.OBJECT},
)

sale_payment_reverse_schema = extend_schema(
    tags=["Sales"],
    summary="Reversar Abono / Recaudo de Venta",
    parameters=[
        OpenApiParameter(
            name="id",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.PATH,
            description="Identificador único de la venta.",
            required=True,
        ),
        OpenApiParameter(
            name="payment_id",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.PATH,
            description="Identificador numérico del pago/recaudo a reversar.",
            required=True,
        ),
    ],
    request=SalePaymentReverseSerializer,
    responses={200: OpenApiTypes.OBJECT},
)

sale_receivables_schema = extend_schema(
    tags=["Sales"],
    summary="Consultar Cartera / Cuentas por Cobrar",
    description="Lista las ventas a crédito o con saldo pendiente junto con totales agregados.",
    parameters=[
        OpenApiParameter(
            "customer_id", OpenApiTypes.INT, OpenApiParameter.QUERY, required=False
        ),
        OpenApiParameter(
            "overdue", OpenApiTypes.BOOL, OpenApiParameter.QUERY, required=False
        ),
        OpenApiParameter(
            "financial_status", OpenApiTypes.STR, OpenApiParameter.QUERY, required=False
        ),
        OpenApiParameter(
            "search", OpenApiTypes.STR, OpenApiParameter.QUERY, required=False
        ),
    ],
    responses={200: OpenApiTypes.OBJECT},
)

sale_receivables_aging_schema = extend_schema(
    tags=["Sales"],
    summary="Aging (Envejecimiento) de Cartera (CxC)",
    description=(
        "Calcula la distribución de cuentas por cobrar en buckets (0-30, 31-60, 61-90, +90 días) "
        "a una fecha de corte usando fechas reales de vencimiento."
    ),
    parameters=[
        OpenApiParameter("customer_id", OpenApiTypes.INT, OpenApiParameter.QUERY, required=False),
        OpenApiParameter("cutoff_date", OpenApiTypes.DATE, OpenApiParameter.QUERY, required=False),
    ],
    responses={200: OpenApiTypes.OBJECT},
)

quick_sale_schema = extend_schema(
    tags=["Sales"],
    summary="Venta Rápida (Flujo POS)",
    description=(
        "Crea y completa una venta en una única operación atómica (flujo POS directo). "
        "Realiza en una sola transacción: validación, creación, cálculo de totales, "
        "descuento de inventario, completado de la venta y generación de comprobante. "
        "Cada solicitud debe incluir un encabezado Idempotency-Key único; los reintentos "
        "deben reutilizar la misma clave."
    ),
    parameters=[
        OpenApiParameter(
            name="Idempotency-Key",
            type=OpenApiTypes.STR,
            location=OpenApiParameter.HEADER,
            description=(
                "Clave única de hasta 128 caracteres. Reutilice la misma clave "
                "al reintentar la misma solicitud."
            ),
            required=True,
        )
    ],
    request=SaleCreateSerializer,
    responses={
        201: OpenApiResponse(
            response=build_api_response_schema(
                name="QuickSaleApiResponse",
                data_serializer=SaleRetrieveSerializer,
            ),
            description="Venta POS completada exitosamente.",
        ),
        400: OpenApiResponse(
            response=ValidationErrorResponseSerializer,
            description="Error en la validación de los datos o stock insuficiente.",
        ),
        401: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="Token inválido, expirado o usuario no autenticado.",
        ),
        403: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description="El usuario no tiene permiso para realizar ventas.",
        ),
        409: OpenApiResponse(
            response=ApiErrorResponseSerializer,
            description=(
                "La clave de idempotencia está en uso o fue reutilizada con "
                "un contenido distinto."
            ),
        ),
    },
    examples=[
        OpenApiExample(
            "Venta Rápida en Efectivo",
            request_only=True,
            value={
                "customer_id": 1,
                "payment_method": "CASH",
                "discount": "0.00",
                "tax": "0.00",
                "notes": "Venta directa en mostrador.",
                "details": [
                    {
                        "product_id": 1,
                        "quantity": "2.00",
                        "unit_price": "15000.00",
                        "discount": "0.00",
                    }
                ],
            },
        ),
        OpenApiExample(
            "Venta Rápida con Tarjeta",
            request_only=True,
            value={
                "customer_id": 1,
                "payment_method": "CARD",
                "discount": "500.00",
                "tax": "19.00",
                "notes": "Pago con tarjeta de débito.",
                "details": [
                    {
                        "product_id": 2,
                        "quantity": "1.00",
                        "unit_price": "45000.00",
                        "discount": "500.00",
                    }
                ],
            },
        ),
    ],
)

sale_partial_return_schema = extend_schema(
    tags=["Sales"],
    summary="Devolución parcial de venta",
    description=(
        "Procesa la devolución parcial de productos sobre una venta completada. "
        "Genera Nota Crédito, reingresa stock en inventario (Kardex) y ajusta "
        "cartera o registra reembolso en caja/tesorería de manera idempotente."
    ),
    responses={200: OpenApiTypes.OBJECT},
)

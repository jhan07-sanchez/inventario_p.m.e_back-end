from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema

profitability_report_schema = extend_schema(
    tags=["Reports"],
    summary="Reporte de Rentabilidad Bruta",
    description=(
        "Calcula ingresos netos (excluyendo IVA y restando Notas Crédito), costo histórico "
        "por promedio ponderado de compras recibidas hasta la fecha de venta, utilidad bruta "
        "y margen porcentual. Marca is_definitive=False si faltan costos históricos."
    ),
    parameters=[
        OpenApiParameter("date_from", OpenApiTypes.DATE, OpenApiParameter.QUERY, required=False),
        OpenApiParameter("date_to", OpenApiTypes.DATE, OpenApiParameter.QUERY, required=False),
        OpenApiParameter("product_id", OpenApiTypes.INT, OpenApiParameter.QUERY, required=False),
        OpenApiParameter("category_id", OpenApiTypes.INT, OpenApiParameter.QUERY, required=False),
        OpenApiParameter(
            "group_by",
            OpenApiTypes.STR,
            OpenApiParameter.QUERY,
            required=False,
            description="product, category, day, month o sale",
        ),
    ],
    responses={200: OpenApiTypes.OBJECT},
)

vat_report_schema = extend_schema(
    tags=["Reports"],
    summary="Reporte IVA Generado vs Descontable",
    description=(
        "Consolida IVA generado en ventas e IVA descontable en compras considerando Notas Crédito, "
        "Notas Débito y exclusión de borradores/anulados, verificable por documento origen."
    ),
    parameters=[
        OpenApiParameter("date_from", OpenApiTypes.DATE, OpenApiParameter.QUERY, required=False),
        OpenApiParameter("date_to", OpenApiTypes.DATE, OpenApiParameter.QUERY, required=False),
    ],
    responses={200: OpenApiTypes.OBJECT},
)

cash_flow_report_schema = extend_schema(
    tags=["Reports"],
    summary="Reporte de Flujo de Caja Real",
    description=(
        "Reporte de entradas, salidas, flujo neto y saldos por período, cuenta financiera y "
        "medio de pago basado únicamente en movimientos reales de Tesorería."
    ),
    parameters=[
        OpenApiParameter("date_from", OpenApiTypes.DATE, OpenApiParameter.QUERY, required=False),
        OpenApiParameter("date_to", OpenApiTypes.DATE, OpenApiParameter.QUERY, required=False),
        OpenApiParameter(
            "group_by",
            OpenApiTypes.STR,
            OpenApiParameter.QUERY,
            required=False,
            description="day, week o month",
        ),
        OpenApiParameter("account_id", OpenApiTypes.INT, OpenApiParameter.QUERY, required=False),
        OpenApiParameter("payment_method", OpenApiTypes.STR, OpenApiParameter.QUERY, required=False),
        OpenApiParameter("include_transfers", OpenApiTypes.BOOL, OpenApiParameter.QUERY, required=False),
    ],
    responses={200: OpenApiTypes.OBJECT},
)

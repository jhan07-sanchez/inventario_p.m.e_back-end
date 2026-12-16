from decimal import Decimal

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from apps.core.enums import PaymentMethod
from apps.invoices.models import Invoice
from apps.sales.dto.sale_detail_dto import SaleDetailDto
from apps.sales.dto.sale_dto import (
    SaleCreateDto,
    SalePayDto,
    SaleUpdateDto,
)
from apps.sales.models import Sale
from apps.sales.serializers.sale_detail_serializer import (
    SaleDetailCreateSerializer,
    SaleDetailSerializer,
)


class SaleInvoiceSummarySerializer(serializers.ModelSerializer):
    """Serializer compacto de la factura asociada a una venta."""

    class Meta:
        model = Invoice
        fields = (
            "id",
            "invoice_number",
            "status",
            "document_type",
        )


class _SaleCustomerHelperMixin:
    """Helpers reutilizables para formateo de cliente y resumen financiero sin N+1."""

    @staticmethod
    def resolve_customer_name(obj) -> str:
        if obj.customer_id is None:
            return "Consumidor Final"
        cust = obj.customer
        return (
            getattr(cust, "business_name", None)
            or f"{getattr(cust, 'first_name', '') or ''} {getattr(cust, 'last_name', '') or ''}".strip()
            or getattr(cust, "document_number", None)
            or ""
        )

    @staticmethod
    def resolve_payment_info(obj) -> dict:
        if not hasattr(obj, "_cached_payment_info"):
            from apps.sales.selectors.sale_selector import SaleSelector

            SaleSelector.attach_payment_totals([obj])
        return obj._cached_payment_info


class SaleListSerializer(_SaleCustomerHelperMixin, serializers.ModelSerializer):
    """
    Serializer utilizado para listar ventas y cartera.
    """

    customer_name = serializers.SerializerMethodField()
    customer_document = serializers.SerializerMethodField()
    invoices_summary = serializers.SerializerMethodField()
    document_badge = serializers.SerializerMethodField()
    total_paid = serializers.SerializerMethodField()
    pending_balance = serializers.SerializerMethodField()
    financial_status = serializers.SerializerMethodField()
    due_date = serializers.SerializerMethodField()
    is_overdue = serializers.SerializerMethodField()

    class Meta:
        model = Sale
        fields = (
            "id_sale",
            "sale_number",
            "sale_type",
            "document_badge",
            "customer",
            "customer_name",
            "customer_document",
            "status",
            "payment_method",
            "sale_date",
            "due_date",
            "is_overdue",
            "subtotal",
            "total",
            "total_paid",
            "pending_balance",
            "financial_status",
            "invoices_summary",
            "is_active",
            "created_at",
        )

    def get_customer_name(self, obj) -> str:
        """Retorna razón social o nombre completo del cliente, o 'Consumidor Final'."""
        return self.resolve_customer_name(obj)

    def get_customer_document(self, obj) -> str:
        """Retorna el documento del cliente o cadena vacía si es NULL."""
        if obj.customer_id is None:
            return ""
        return obj.customer.document_number or ""

    @extend_schema_field(
        SaleInvoiceSummarySerializer(many=True),
    )
    def get_invoices_summary(self, obj):
        invoices = getattr(obj, "prefetched_invoices", None)
        if invoices is None:
            invoices = obj.invoices.filter(is_active=True)

        return [SaleInvoiceSummarySerializer(invoice).data for invoice in invoices]

    def get_document_badge(self, obj) -> str:
        """
        Determina si la venta generó una factura formal o un ticket POS.
        """
        invoices = getattr(obj, "prefetched_invoices", None)
        if invoices is None:
            invoices = obj.invoices.filter(is_active=True)

        for inv in invoices:
            if inv.document_type == "SALE_INVOICE" and inv.status != "CANCELLED":
                return "FACTURA"
        return "POS"

    @extend_schema_field(OpenApiTypes.STR)
    def get_total_paid(self, obj) -> str:
        return str(self.resolve_payment_info(obj)["total_paid"])

    def get_pending_balance(self, obj) -> str:
        return str(self.resolve_payment_info(obj)["pending_balance"])

    def get_financial_status(self, obj) -> str:
        return self.resolve_payment_info(obj)["financial_status"]

    def get_due_date(self, obj) -> str | None:
        return self.resolve_payment_info(obj)["due_date"]

    def get_is_overdue(self, obj) -> bool:
        return bool(self.resolve_payment_info(obj)["is_overdue"])


class SaleRetrieveSerializer(_SaleCustomerHelperMixin, serializers.ModelSerializer):
    """
    Serializer utilizado para consultar el detalle completo
    de una venta.
    """

    customer_name = serializers.SerializerMethodField()
    customer_document = serializers.SerializerMethodField()
    customer_obj = serializers.SerializerMethodField()
    details = SaleDetailSerializer(
        many=True,
        read_only=True,
    )
    invoices_summary = serializers.SerializerMethodField()
    total_paid = serializers.SerializerMethodField()
    pending_balance = serializers.SerializerMethodField()
    financial_status = serializers.SerializerMethodField()
    due_date = serializers.SerializerMethodField()
    is_overdue = serializers.SerializerMethodField()

    class Meta:
        model = Sale
        fields = (
            "id_sale",
            "sale_number",
            "sale_type",
            "customer",
            "customer_obj",
            "customer_name",
            "customer_document",
            "user",
            "status",
            "sale_date",
            "due_date",
            "is_overdue",
            "subtotal",
            "discount",
            "tax",
            "total",
            "total_paid",
            "pending_balance",
            "financial_status",
            "payment_method",
            "amount_received",
            "change_amount",
            "notes",
            "details",
            "invoices_summary",
            "is_active",
            "created_at",
            "updated_at",
        )

    def get_customer_name(self, obj) -> str:
        """Retorna razón social o nombre completo del cliente, o 'Consumidor Final'."""
        return self.resolve_customer_name(obj)

    def get_customer_document(self, obj) -> str:
        """Retorna el documento del cliente o cadena vacía si es NULL."""
        if obj.customer_id is None:
            return ""
        return obj.customer.document_number or ""

    def get_customer_obj(self, obj) -> dict:
        """Retorna un objeto de cliente serializado manualmente si existe."""
        if obj.customer_id is None:
            return {}
        return {
            "id": obj.customer.id_customer,
            "business_name": obj.customer.business_name,
            "first_name": obj.customer.first_name,
            "last_name": obj.customer.last_name,
            "document_type": obj.customer.document_type,
            "document_number": obj.customer.document_number,
            "email": obj.customer.email,
            "mobile": obj.customer.mobile,
            "phone": obj.customer.phone,
        }

    @extend_schema_field(
        SaleInvoiceSummarySerializer(many=True),
    )
    def get_invoices_summary(self, obj):
        invoices = getattr(obj, "prefetched_invoices", None)
        if invoices is None:
            invoices = obj.invoices.filter(is_active=True)

        return [SaleInvoiceSummarySerializer(invoice).data for invoice in invoices]

    def get_total_paid(self, obj) -> str:
        return str(self.resolve_payment_info(obj)["total_paid"])

    def get_pending_balance(self, obj) -> str:
        return str(self.resolve_payment_info(obj)["pending_balance"])

    def get_financial_status(self, obj) -> str:
        return self.resolve_payment_info(obj)["financial_status"]

    def get_due_date(self, obj) -> str | None:
        return self.resolve_payment_info(obj)["due_date"]

    def get_is_overdue(self, obj) -> bool:
        return bool(self.resolve_payment_info(obj)["is_overdue"])


class SaleCreateSerializer(serializers.Serializer):
    """
    Serializer utilizado para crear una venta.

    La transformación de los datos validados hacia el DTO
    se realiza mediante to_dto().
    """

    customer_id = serializers.IntegerField(
        required=False,
        allow_null=True,
        default=None,
        help_text="ID del cliente. NULL o ausente = Consumidor Final.",
    )

    payment_method = serializers.ChoiceField(
        choices=Sale.PaymentMethod.choices,
        required=False,
        default=Sale.PaymentMethod.CASH,
    )

    discount = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        required=False,
        default=Decimal("0.00"),
        min_value=Decimal("0.00"),
    )

    tax = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        required=False,
        default=Decimal("0.00"),
        min_value=Decimal("0.00"),
    )

    amount_received = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        required=False,
        allow_null=True,
        default=None,
        min_value=Decimal("0.00"),
        help_text="Efectivo recibido del cliente (POS). Requerido cuando payment_method=CASH.",
    )

    generate_invoice = serializers.BooleanField(
        required=False,
        default=False,
        help_text=(
            "True genera documento SALE_INVOICE (factura formal). "
            "False genera documento POS_TICKET. Si se omite, se genera un "
            "documento POS_TICKET. El backend resuelve la plantilla."
        ),
    )

    apply_configured_tax = serializers.BooleanField(
        required=False,
        default=False,
        help_text="Si es True, calcula el impuesto automáticamente según TAX_ENABLED y DEFAULT_TAX_RATE.",
    )

    notes = serializers.CharField(
        required=False,
        allow_null=True,
        allow_blank=True,
    )

    due_date = serializers.DateField(
        required=False,
        allow_null=True,
        default=None,
        help_text="Fecha de vencimiento opcional para ventas a crédito.",
    )

    cash_session_id = serializers.IntegerField(
        required=False,
        allow_null=True,
        default=None,
    )

    financial_account_id = serializers.IntegerField(
        required=False,
        allow_null=True,
        default=None,
    )

    details = SaleDetailCreateSerializer(
        many=True,
        required=True,
        allow_empty=False,
    )

    def to_dto(self, company_id: int | None = None) -> SaleCreateDto:
        """
        Convierte los datos validados en un SaleCreateDto.
        """

        validated_data = self.validated_data
        details_data = validated_data.get("details", [])

        details_dto = [
            SaleDetailDto(
                product_id=detail["product_id"],
                quantity=detail["quantity"],
                unit_price=detail.get("unit_price"),
                discount=detail.get(
                    "discount",
                    Decimal("0.00"),
                ),
            )
            for detail in details_data
        ]

        amount_received = validated_data.get("amount_received")

        return SaleCreateDto(
            customer_id=validated_data.get("customer_id"),
            company_id=company_id,
            details=tuple(details_dto),
            discount=validated_data.get("discount", Decimal("0.00")),
            tax=validated_data.get("tax", Decimal("0.00")),
            payment_method=validated_data.get(
                "payment_method",
                Sale.PaymentMethod.CASH,
            ),
            notes=validated_data.get("notes") or "",
            amount_received=amount_received,
            change_amount=None,  # Calculado exactamente en SaleService con el total final de la venta
            generate_invoice=validated_data.get("generate_invoice", False),
            apply_configured_tax=validated_data.get("apply_configured_tax", False),
            due_date=validated_data.get("due_date"),
            cash_session_id=validated_data.get("cash_session_id"),
            financial_account_id=validated_data.get("financial_account_id"),
        )


class SaleUpdateSerializer(serializers.Serializer):
    """
    Serializer utilizado para actualizar los campos permitidos
    de una venta.
    """

    customer_id = serializers.IntegerField(
        required=False,
        allow_null=True,
    )

    payment_method = serializers.ChoiceField(
        choices=Sale.PaymentMethod.choices,
        required=False,
        allow_null=True,
    )

    notes = serializers.CharField(
        required=False,
        allow_null=True,
        allow_blank=True,
    )

    def to_dto(self) -> SaleUpdateDto:
        """
        Convierte los datos validados en un SaleUpdateDto.
        """

        validated_data = self.validated_data

        return SaleUpdateDto(
            customer_id=validated_data.get("customer_id"),
            payment_method=validated_data.get("payment_method"),
            notes=validated_data.get("notes"),
        )


class SaleCancelSerializer(serializers.Serializer):
    """Serializer para validar el motivo obligatorio de anulación de una venta."""

    reason = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=500,
    )
    cancellation_reason = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=500,
    )
    motivo = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=500,
    )
    cash_session_id = serializers.IntegerField(
        required=False,
        allow_null=True,
        default=None,
    )

    def validate(self, attrs):
        raw_reason = (
            attrs.get("reason")
            or attrs.get("cancellation_reason")
            or attrs.get("motivo")
            or ""
        )
        cleaned = raw_reason.strip()
        if len(cleaned) < 5:
            raise serializers.ValidationError(
                {
                    "reason": (
                        "Debe indicar un motivo de anulación obligatorio de al menos 5 caracteres."
                    )
                }
            )
        attrs["reason"] = cleaned
        return attrs


class SalePaySerializer(serializers.Serializer):
    """Serializer para registrar un abono parcial o total de cartera sobre una venta."""

    amount = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        min_value=Decimal("0.01"),
    )
    payment_method = serializers.ChoiceField(
        choices=PaymentMethod.choices,
        help_text="Método de pago del recaudo (CASH, CARD, TRANSFER, OTHER).",
    )

    def validate_payment_method(self, value: str) -> str:
        if value == PaymentMethod.CREDIT:
            raise serializers.ValidationError(
                "El método 'Crédito' no es válido para registrar un abono o recaudo."
            )
        return value

    reference = serializers.CharField(
        max_length=100,
        required=False,
        allow_blank=True,
        default="",
    )
    notes = serializers.CharField(
        required=False,
        allow_blank=True,
        default="",
    )
    cash_session_id = serializers.IntegerField(
        required=False,
        allow_null=True,
        default=None,
    )
    financial_account_id = serializers.IntegerField(
        required=False,
        allow_null=True,
        default=None,
    )

    def to_dto(self) -> SalePayDto:
        data = self.validated_data
        return SalePayDto(
            amount=data["amount"],
            payment_method=data["payment_method"],
            reference=(data.get("reference") or "").strip(),
            notes=(data.get("notes") or "").strip(),
            cash_session_id=data.get("cash_session_id"),
            financial_account_id=data.get("financial_account_id"),
        )


class SalePaymentReverseSerializer(serializers.Serializer):
    """Serializer para reversar un abono o recaudo específico de una venta."""

    reason = serializers.CharField(
        max_length=500,
        required=True,
        allow_blank=False,
    )
    cash_session_id = serializers.IntegerField(
        required=False,
        allow_null=True,
        default=None,
    )

    def validate_reason(self, value: str) -> str:
        cleaned = (value or "").strip()
        if len(cleaned) < 5:
            raise serializers.ValidationError(
                "Debe indicar un motivo de al menos 5 caracteres para reversar el recaudo."
            )
        return cleaned


class PartialReturnItemSerializer(serializers.Serializer):
    product_id = serializers.IntegerField(required=True)
    quantity = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        required=True,
        min_value=Decimal("0.01"),
    )


class PartialReturnSerializer(serializers.Serializer):
    """Serializer para devoluciones parciales de productos sobre ventas o compras."""

    items = PartialReturnItemSerializer(many=True, required=True, allow_empty=False)
    reason = serializers.CharField(max_length=255, required=True, allow_blank=False)
    refund = serializers.BooleanField(required=False, default=False)
    refund_method = serializers.ChoiceField(
        choices=Sale.PaymentMethod.choices,
        required=False,
        allow_null=True,
        default=None,
    )
    cash_session_id = serializers.IntegerField(
        required=False,
        allow_null=True,
        default=None,
    )
    financial_account_id = serializers.IntegerField(
        required=False,
        allow_null=True,
        default=None,
    )

    def validate_reason(self, value: str) -> str:
        cleaned = (value or "").strip()
        if len(cleaned) < 5:
            raise serializers.ValidationError(
                "Debe indicar un motivo de al menos 5 caracteres para la devolución."
            )
        return cleaned

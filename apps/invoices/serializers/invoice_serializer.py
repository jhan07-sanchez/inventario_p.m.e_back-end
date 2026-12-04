from decimal import Decimal

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from apps.invoices.dto.invoice_dto import (
    InvoiceCreateDTO,
    InvoiceItemCreateDTO,
    InvoiceUpdateDTO,
)
from apps.invoices.models import Invoice, InvoiceItem
from apps.invoices.serializers.invoice_template_serializer import (
    InvoiceTemplateRetrieveSerializer,
)


class InvoiceItemSerializer(serializers.ModelSerializer):
    product_name = serializers.CharField(source="product.name", read_only=True)
    product_code = serializers.CharField(source="product.code", read_only=True)

    class Meta:
        model = InvoiceItem
        fields = (
            "id",
            "product",
            "product_name",
            "product_code",
            "quantity",
            "unit_price",
            "discount",
            "tax",
            "subtotal",
        )


class InvoiceListSerializer(serializers.ModelSerializer):
    template_name = serializers.CharField(source="template.name", read_only=True)

    class Meta:
        model = Invoice
        fields = (
            "id",
            "invoice_number",
            "document_type",
            "status",
            "issue_date",
            "due_date",
            "template",
            "template_name",
            "purchase",
            "sale",
            "subtotal",
            "total",
            "is_active",
            "created_at",
        )


class InvoiceRetrieveSerializer(serializers.ModelSerializer):
    template = InvoiceTemplateRetrieveSerializer(read_only=True)
    items = InvoiceItemSerializer(many=True, read_only=True)
    total_paid = serializers.SerializerMethodField()
    pending_balance = serializers.SerializerMethodField()
    payment_status = serializers.SerializerMethodField()

    class Meta:
        model = Invoice
        fields = (
            "id",
            "invoice_number",
            "document_type",
            "status",
            "issue_date",
            "due_date",
            "template",
            "purchase",
            "sale",
            "subtotal",
            "discount",
            "tax",
            "total",
            "total_paid",
            "pending_balance",
            "payment_status",
            "notes",
            "company_name_snapshot",
            "company_tax_id_snapshot",
            "company_address_snapshot",
            "company_phone_snapshot",
            "company_email_snapshot",
            "items",
            "is_active",
            "created_at",
            "updated_at",
        )

    def _get_payment_info(self, obj):
        if not hasattr(obj, "_cached_payment_info"):
            from decimal import Decimal

            from django.db.models import Sum

            from apps.cash.models.payment import Payment

            paid = Decimal("0.00")
            if obj.purchase_id:
                from apps.purchases.selectors.purchase_selector import PurchaseSelector

                paid = Payment.objects.filter(
                    PurchaseSelector.get_purchase_payment_filter(obj.purchase_id),
                    status=Payment.PaymentStatus.COMPLETED,
                    is_active=True,
                ).aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
            elif obj.sale_id:
                paid = Payment.objects.filter(
                    sale_id=obj.sale_id,
                    status=Payment.PaymentStatus.COMPLETED,
                    is_active=True,
                ).aggregate(total=Sum("amount"))["total"] or Decimal("0.00")

            diff = obj.total - paid
            pending = diff if diff > Decimal("0.00") else Decimal("0.00")
            if paid >= obj.total and obj.total > Decimal("0.00"):
                p_status = "PAID"
            elif paid > Decimal("0.00"):
                p_status = "PARTIAL"
            else:
                p_status = "UNPAID"

            obj._cached_payment_info = {
                "total_paid": paid,
                "pending_balance": pending,
                "payment_status": p_status,
            }
        return obj._cached_payment_info

    @extend_schema_field(OpenApiTypes.DECIMAL)
    def get_total_paid(self, obj):
        return self._get_payment_info(obj)["total_paid"]

    @extend_schema_field(OpenApiTypes.DECIMAL)
    def get_pending_balance(self, obj):
        return self._get_payment_info(obj)["pending_balance"]

    @extend_schema_field(OpenApiTypes.STR)
    def get_payment_status(self, obj):
        return self._get_payment_info(obj)["payment_status"]


class InvoiceItemCreateSerializer(serializers.Serializer):
    product_id = serializers.IntegerField(required=True)
    quantity = serializers.DecimalField(
        max_digits=12, decimal_places=2, required=True, min_value=Decimal("0.01")
    )
    unit_price = serializers.DecimalField(
        max_digits=12, decimal_places=2, required=True, min_value=Decimal("0.00")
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


class InvoiceCreateSerializer(serializers.Serializer):
    document_type = serializers.ChoiceField(
        choices=Invoice.DocumentType.choices, required=True
    )
    template_id = serializers.IntegerField(required=True)
    invoice_number = serializers.CharField(max_length=50, required=True)
    issue_date = serializers.DateField(required=False, allow_null=True)
    due_date = serializers.DateField(required=False, allow_null=True)
    purchase_id = serializers.IntegerField(required=False, allow_null=True)
    sale_id = serializers.IntegerField(required=False, allow_null=True)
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
    notes = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    items = InvoiceItemCreateSerializer(many=True, required=True, allow_empty=False)

    def to_dto(self, company_id: int | None = None) -> InvoiceCreateDTO:
        validated_data = self.validated_data
        items_data = validated_data.get("items", [])

        items_dto = [
            InvoiceItemCreateDTO(
                product_id=item["product_id"],
                quantity=item["quantity"],
                unit_price=item["unit_price"],
                discount=item.get("discount", Decimal("0.00")),
                tax=item.get("tax", Decimal("0.00")),
            )
            for item in items_data
        ]

        return InvoiceCreateDTO(
            document_type=validated_data["document_type"],
            template_id=validated_data["template_id"],
            invoice_number=validated_data["invoice_number"],
            issue_date=validated_data.get("issue_date"),
            due_date=validated_data.get("due_date"),
            purchase_id=validated_data.get("purchase_id"),
            sale_id=validated_data.get("sale_id"),
            discount=validated_data.get("discount", Decimal("0.00")),
            tax=validated_data.get("tax", Decimal("0.00")),
            notes=validated_data.get("notes"),
            items=items_dto,
            company_id=company_id,
        )


class InvoiceUpdateSerializer(serializers.Serializer):
    issue_date = serializers.DateField(required=False, allow_null=True)
    due_date = serializers.DateField(required=False, allow_null=True)
    notes = serializers.CharField(required=False, allow_null=True, allow_blank=True)

    def to_dto(self) -> InvoiceUpdateDTO:
        validated_data = self.validated_data
        return InvoiceUpdateDTO(
            issue_date=validated_data.get("issue_date"),
            due_date=validated_data.get("due_date"),
            notes=validated_data.get("notes"),
        )

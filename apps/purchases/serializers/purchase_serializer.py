from decimal import Decimal

from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from apps.core.enums import PaymentMethod
from apps.purchases.dto.purchase_dto import (
    PurchaseCreateDTO,
    PurchaseDetailCreateDTO,
    PurchasePayDTO,
    PurchaseUpdateDTO,
)
from apps.purchases.models import Purchase, PurchaseDetail
from apps.suppliers.serializers.supplier_serializer import SupplierListSerializer


class PurchaseDetailSerializer(serializers.ModelSerializer):
    product_name = serializers.CharField(source="product.name", read_only=True)
    product_code = serializers.CharField(source="product.code", read_only=True)

    class Meta:
        model = PurchaseDetail
        fields = (
            "id_purchase_detail",
            "product",
            "product_name",
            "product_code",
            "quantity",
            "unit_price",
            "subtotal",
        )


class PurchaseListSerializer(serializers.ModelSerializer):
    supplier_name = serializers.CharField(
        source="supplier.business_name", read_only=True, default=""
    )
    supplier_document = serializers.CharField(
        source="supplier.document_number", read_only=True
    )
    total_paid = serializers.SerializerMethodField()
    pending_balance = serializers.SerializerMethodField()
    is_fully_paid = serializers.SerializerMethodField()
    payment_status = serializers.SerializerMethodField()

    class Meta:
        model = Purchase
        fields = (
            "id_purchase",
            "supplier",
            "supplier_name",
            "supplier_document",
            "status",
            "issue_date",
            "subtotal",
            "total",
            "total_paid",
            "pending_balance",
            "is_fully_paid",
            "payment_status",
            "is_active",
            "created_at",
        )

    def _get_paid_amount(self, obj):
        if not hasattr(obj, "_cached_paid"):
            from apps.purchases.selectors.purchase_selector import PurchaseSelector

            obj._cached_paid = PurchaseSelector.get_purchase_paid_total(
                obj.id_purchase,
                company_id=getattr(obj, "company_id", None),
            )
        return obj._cached_paid

    @extend_schema_field(serializers.DecimalField(max_digits=12, decimal_places=2))
    def get_total_paid(self, obj):
        return self._get_paid_amount(obj)

    @extend_schema_field(serializers.DecimalField(max_digits=12, decimal_places=2))
    def get_pending_balance(self, obj):
        paid = self._get_paid_amount(obj)
        diff = obj.total - paid
        return diff if diff > Decimal("0.00") else Decimal("0.00")

    @extend_schema_field(serializers.BooleanField())
    def get_is_fully_paid(self, obj):
        return self.get_pending_balance(obj) <= Decimal("0.00")

    @extend_schema_field(serializers.CharField())
    def get_payment_status(self, obj):
        paid = self._get_paid_amount(obj)
        if paid >= obj.total:
            return "PAID"
        elif paid > Decimal("0.00"):
            return "PARTIAL"
        return "UNPAID"


class PurchaseRetrieveSerializer(serializers.ModelSerializer):
    supplier = SupplierListSerializer(read_only=True)
    details = PurchaseDetailSerializer(many=True, read_only=True)
    invoices_summary = serializers.SerializerMethodField()
    total_paid = serializers.SerializerMethodField()
    pending_balance = serializers.SerializerMethodField()
    is_fully_paid = serializers.SerializerMethodField()
    payment_status = serializers.SerializerMethodField()
    payments_summary = serializers.SerializerMethodField()

    class Meta:
        model = Purchase
        fields = (
            "id_purchase",
            "supplier",
            "status",
            "issue_date",
            "subtotal",
            "total",
            "total_paid",
            "pending_balance",
            "is_fully_paid",
            "payment_status",
            "payments_summary",
            "notes",
            "details",
            "invoices_summary",
            "is_active",
            "created_at",
            "updated_at",
        )

    def _get_paid_amount(self, obj):
        if not hasattr(obj, "_cached_paid"):
            from apps.purchases.selectors.purchase_selector import PurchaseSelector

            obj._cached_paid = PurchaseSelector.get_purchase_paid_total(
                obj.id_purchase,
                company_id=getattr(obj, "company_id", None),
            )
        return obj._cached_paid

    @extend_schema_field(serializers.DecimalField(max_digits=12, decimal_places=2))
    def get_total_paid(self, obj):
        return self._get_paid_amount(obj)

    @extend_schema_field(serializers.DecimalField(max_digits=12, decimal_places=2))
    def get_pending_balance(self, obj):
        paid = self._get_paid_amount(obj)
        diff = obj.total - paid
        return diff if diff > Decimal("0.00") else Decimal("0.00")

    @extend_schema_field(serializers.BooleanField())
    def get_is_fully_paid(self, obj):
        return self.get_pending_balance(obj) <= Decimal("0.00")

    @extend_schema_field(serializers.CharField())
    def get_payment_status(self, obj):
        paid = self._get_paid_amount(obj)
        if paid >= obj.total:
            return "PAID"
        elif paid > Decimal("0.00"):
            return "PARTIAL"
        return "UNPAID"

    @extend_schema_field(serializers.ListField(child=serializers.DictField()))
    def get_payments_summary(self, obj):
        from apps.cash.models.payment import Payment
        from apps.purchases.selectors.purchase_selector import PurchaseSelector

        payments = Payment.objects.filter(
            PurchaseSelector.get_purchase_payment_filter(
                obj.id_purchase,
                company_id=getattr(obj, "company_id", None),
            ),
            is_active=True,
        ).order_by("-created_at")

        return [
            {
                "id_payment": p.id_payment,
                "amount": str(p.amount),
                "payment_method": p.payment_method,
                "payment_method_display": p.get_payment_method_display(),
                "status": p.status,
                "reference": p.reference,
                "notes": p.notes,
                "created_at": p.created_at.isoformat() if p.created_at else None,
            }
            for p in payments
        ]

    @extend_schema_field(serializers.ListField(child=serializers.DictField()))
    def get_invoices_summary(self, obj):
        if hasattr(obj, "prefetched_invoices"):
            return [
                {
                    "id": inv.id,
                    "invoice_number": inv.invoice_number,
                    "status": inv.status,
                    "document_type": inv.document_type,
                }
                for inv in obj.prefetched_invoices
                if getattr(inv, "is_active", True)
            ]
        invoices = obj.invoices.filter(is_active=True).values(
            "id", "invoice_number", "status", "document_type"
        )
        return list(invoices)


class PurchaseDetailCreateSerializer(serializers.Serializer):
    product_id = serializers.IntegerField(required=True)
    quantity = serializers.DecimalField(
        max_digits=12, decimal_places=2, required=True, min_value=Decimal("0.01")
    )
    unit_price = serializers.DecimalField(
        max_digits=12, decimal_places=2, required=True, min_value=Decimal("0.00")
    )


class PurchaseCreateSerializer(serializers.Serializer):
    supplier_id = serializers.IntegerField(required=True)
    issue_date = serializers.DateField(required=False, allow_null=True)
    notes = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    details = PurchaseDetailCreateSerializer(
        many=True, required=True, allow_empty=False
    )

    def to_dto(self, company_id: int | None = None) -> PurchaseCreateDTO:
        validated_data = self.validated_data
        details_data = validated_data.get("details", [])

        details_dto = [
            PurchaseDetailCreateDTO(
                product_id=detail["product_id"],
                quantity=detail["quantity"],
                unit_price=detail["unit_price"],
            )
            for detail in details_data
        ]

        return PurchaseCreateDTO(
            supplier_id=validated_data["supplier_id"],
            issue_date=validated_data.get("issue_date"),
            notes=validated_data.get("notes"),
            details=details_dto,
            company_id=company_id,
        )


class PurchaseUpdateSerializer(serializers.Serializer):
    issue_date = serializers.DateField(required=False, allow_null=True)
    notes = serializers.CharField(required=False, allow_null=True, allow_blank=True)

    def to_dto(self) -> PurchaseUpdateDTO:
        validated_data = self.validated_data
        return PurchaseUpdateDTO(
            issue_date=validated_data.get("issue_date"),
            notes=validated_data.get("notes"),
        )


class PurchasePaySerializer(serializers.Serializer):
    """Serializer para registrar el pago de una compra."""

    amount = serializers.DecimalField(
        max_digits=12, decimal_places=2, required=True, min_value=Decimal("0.01")
    )
    payment_method = serializers.ChoiceField(
        choices=PaymentMethod.choices, default=PaymentMethod.CASH
    )
    cash_session_id = serializers.IntegerField(
        required=False, allow_null=True, default=None, min_value=1
    )
    financial_account_id = serializers.IntegerField(
        required=False, allow_null=True, default=None, min_value=1
    )
    reference = serializers.CharField(
        required=False, allow_blank=True, default="", max_length=100
    )
    notes = serializers.CharField(required=False, allow_blank=True, default="")

    def validate_payment_method(self, value: str) -> str:
        if value == PaymentMethod.CREDIT:
            raise serializers.ValidationError(
                "El método de pago 'Crédito' no es válido para registrar un pago o abono a proveedor."
            )
        return value

    def validate(self, attrs):
        payment_method = attrs.get("payment_method", PaymentMethod.CASH)
        if PaymentMethod.is_cash(payment_method):
            attrs["financial_account_id"] = None
        elif not attrs.get("financial_account_id"):
            raise serializers.ValidationError(
                {
                    "financial_account_id": (
                        "Debe seleccionar una cuenta financiera (Banco/Tesorería) "
                        "para registrar pagos no realizados en efectivo."
                    )
                }
            )
        return attrs

    def to_dto(self) -> PurchasePayDTO:
        return PurchasePayDTO(
            amount=self.validated_data["amount"],
            payment_method=self.validated_data.get(
                "payment_method", PaymentMethod.CASH
            ),
            cash_session_id=self.validated_data.get("cash_session_id"),
            financial_account_id=self.validated_data.get("financial_account_id"),
            reference=(self.validated_data.get("reference") or "").strip(),
            notes=(self.validated_data.get("notes") or "").strip(),
        )


class PurchasePaymentReverseSerializer(serializers.Serializer):
    """Serializer para reversar de forma auditable un pago o abono a proveedor."""

    reason = serializers.CharField(required=True, min_length=5, max_length=500)
    cash_session_id = serializers.IntegerField(
        required=False, allow_null=True, default=None, min_value=1
    )

    def validate_reason(self, value: str) -> str:
        clean = (value or "").strip()
        if len(clean) < 5:
            raise serializers.ValidationError(
                "El motivo del reverso debe tener al menos 5 caracteres."
            )
        return clean


class PurchasePayableListSerializer(serializers.ModelSerializer):
    """
    Serializer especializado para el módulo de Cuentas por Pagar (CxP).
    Expone información documental, saldo pendiente, mora, antigüedad y estado financiero
    usando datos pre-adjuntados en batch para evitar consultas N+1.
    """

    purchase_number = serializers.SerializerMethodField()
    document_number = serializers.SerializerMethodField()
    supplier_name = serializers.SerializerMethodField()
    supplier_document = serializers.CharField(
        source="supplier.document_number", read_only=True, default=""
    )
    issue_date = serializers.SerializerMethodField()
    due_date = serializers.SerializerMethodField()
    total_paid = serializers.SerializerMethodField()
    pending_balance = serializers.SerializerMethodField()
    days_overdue = serializers.SerializerMethodField()
    age_days = serializers.SerializerMethodField()
    aging_bucket = serializers.SerializerMethodField()
    is_overdue = serializers.SerializerMethodField()
    financial_status = serializers.SerializerMethodField()
    payment_method = serializers.SerializerMethodField()
    invoices_summary = serializers.SerializerMethodField()

    class Meta:
        model = Purchase
        fields = (
            "id_purchase",
            "purchase_number",
            "document_number",
            "supplier",
            "supplier_name",
            "supplier_document",
            "status",
            "issue_date",
            "due_date",
            "total",
            "total_paid",
            "pending_balance",
            "days_overdue",
            "age_days",
            "aging_bucket",
            "is_overdue",
            "financial_status",
            "payment_method",
            "invoices_summary",
            "created_at",
        )

    @staticmethod
    def _resolve_info(obj) -> dict:
        if not hasattr(obj, "_cached_payable_info"):
            from apps.purchases.selectors.purchase_payable_selector import (
                PurchasePayableSelector,
            )

            PurchasePayableSelector.attach_payable_metadata([obj])
        return obj._cached_payable_info

    def get_purchase_number(self, obj) -> str:
        return self._resolve_info(obj)["purchase_number"]

    def get_document_number(self, obj) -> str:
        return self._resolve_info(obj)["document_number"]

    def get_supplier_name(self, obj) -> str:
        return self._resolve_info(obj)["supplier_name"]

    def get_issue_date(self, obj) -> str | None:
        d = self._resolve_info(obj)["issue_date"]
        return str(d) if d else None

    def get_due_date(self, obj) -> str | None:
        d = self._resolve_info(obj)["due_date"]
        return str(d) if d else None

    @extend_schema_field(serializers.DecimalField(max_digits=12, decimal_places=2))
    def get_total_paid(self, obj):
        return self._resolve_info(obj)["total_paid"]

    @extend_schema_field(serializers.DecimalField(max_digits=12, decimal_places=2))
    def get_pending_balance(self, obj):
        return self._resolve_info(obj)["pending_balance"]

    def get_days_overdue(self, obj) -> int:
        return int(self._resolve_info(obj)["days_overdue"])

    def get_age_days(self, obj) -> int:
        return int(self._resolve_info(obj)["age_days"])

    def get_aging_bucket(self, obj) -> str:
        return self._resolve_info(obj)["aging_bucket"]

    def get_is_overdue(self, obj) -> bool:
        return bool(self._resolve_info(obj)["is_overdue"])

    def get_financial_status(self, obj) -> str:
        return self._resolve_info(obj)["financial_status"]

    def get_payment_method(self, obj) -> str | None:
        return self._resolve_info(obj)["payment_method"]

    @extend_schema_field(serializers.ListField(child=serializers.DictField()))
    def get_invoices_summary(self, obj):
        invoices = getattr(obj, "prefetched_invoices", None)
        if invoices is None:
            invoices = obj.invoices.filter(is_active=True)
        return [
            {
                "id": inv.id,
                "invoice_number": inv.invoice_number,
                "status": inv.status,
                "document_type": inv.document_type,
                "due_date": str(inv.due_date) if getattr(inv, "due_date", None) else None,
            }
            for inv in invoices
            if getattr(inv, "is_active", True)
        ]

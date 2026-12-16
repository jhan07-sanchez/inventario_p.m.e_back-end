from decimal import Decimal

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from apps.core.enums import PaymentMethod
from apps.invoices.dto.invoice_dto import (
    InvoiceCreateDTO,
    InvoiceItemCreateDTO,
    InvoiceUpdateDTO,
)
from apps.invoices.dto.note_dto import (
    CreditNoteCreateDTO,
    DebitNoteCreateDTO,
    NoteItemInputDTO,
)
from apps.invoices.models import Invoice, InvoiceItem
from apps.invoices.serializers.invoice_template_serializer import (
    InvoiceTemplateRetrieveSerializer,
)


class InvoiceItemSerializer(serializers.ModelSerializer):
    product_name = serializers.SerializerMethodField()
    product_code = serializers.SerializerMethodField()

    class Meta:
        model = InvoiceItem
        fields = (
            "id",
            "product",
            "product_name",
            "product_code",
            "description",
            "quantity",
            "unit_price",
            "discount",
            "tax",
            "subtotal",
        )

    @extend_schema_field(OpenApiTypes.STR)
    def get_product_name(self, obj):
        if getattr(obj, "product", None):
            return obj.product.name
        return getattr(obj, "description", "") or "Concepto"

    @extend_schema_field(OpenApiTypes.STR)
    def get_product_code(self, obj):
        if getattr(obj, "product", None):
            return obj.product.code
        return ""


class InvoiceListSerializer(serializers.ModelSerializer):
    template_name = serializers.CharField(source="template.name", read_only=True)
    sale_number = serializers.SerializerMethodField()
    sale_status = serializers.SerializerMethodField()
    origin_invoice_number = serializers.SerializerMethodField()
    customer_name = serializers.SerializerMethodField()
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
            "template_name",
            "purchase",
            "sale",
            "origin_invoice",
            "origin_invoice_number",
            "note_concept",
            "adjustment_reason",
            "affects_inventory",
            "refunded_amount",
            "sale_number",
            "sale_status",
            "customer_name",
            "subtotal",
            "tax",
            "total",
            "total_paid",
            "pending_balance",
            "payment_status",
            "is_active",
            "created_at",
        )

    @extend_schema_field(OpenApiTypes.STR)
    def get_sale_number(self, obj):
        sale = getattr(obj, "sale", None)
        return sale.sale_number if sale else ""

    @extend_schema_field(OpenApiTypes.STR)
    def get_origin_invoice_number(self, obj):
        orig = getattr(obj, "origin_invoice", None)
        return orig.invoice_number if orig else ""

    @extend_schema_field(OpenApiTypes.STR)
    def get_note_concept_label(self, obj):
        return obj.get_note_concept_display() if getattr(obj, "note_concept", "") else ""

    @extend_schema_field(OpenApiTypes.STR)
    def get_fiscal_compliance_notice(self, obj):
        if obj.document_type in (
            Invoice.DocumentType.CREDIT_NOTE,
            Invoice.DocumentType.DEBIT_NOTE,
        ):
            return (
                "Documento interno comercial/financiero. No equivale a validación "
                "electrónica DIAN (requiere XML UBL 2.1, firma digital y CUDE)."
            )
        return ""

    @extend_schema_field(OpenApiTypes.STR)
    def get_sale_status(self, obj):
        sale = getattr(obj, "sale", None)
        return sale.status if sale else ""

    @extend_schema_field(OpenApiTypes.STR)
    def get_customer_name(self, obj):
        sale = getattr(obj, "sale", None)
        if sale:
            if sale.customer:
                return (
                    sale.customer.business_name
                    or f"{sale.customer.first_name} {sale.customer.last_name}".strip()
                    or sale.customer.document_number
                )
            return "Consumidor Final"
        purchase = getattr(obj, "purchase", None)
        if purchase and getattr(purchase, "supplier", None):
            sup = purchase.supplier
            return (
                sup.business_name
                or f"{sup.first_name} {sup.last_name}".strip()
                or sup.document_number
            )
        return ""

    def _get_cached_pay(self, obj) -> dict:
        if hasattr(obj, "_cached_payment_info"):
            return obj._cached_payment_info
        return {
            "total_paid": Decimal("0.00"),
            "pending_balance": obj.total,
            "payment_status": "UNPAID",
        }

    @extend_schema_field(OpenApiTypes.DECIMAL)
    def get_total_paid(self, obj):
        return self._get_cached_pay(obj)["total_paid"]

    @extend_schema_field(OpenApiTypes.DECIMAL)
    def get_pending_balance(self, obj):
        return self._get_cached_pay(obj)["pending_balance"]

    @extend_schema_field(OpenApiTypes.STR)
    def get_payment_status(self, obj):
        return self._get_cached_pay(obj)["payment_status"]


class InvoiceRetrieveSerializer(serializers.ModelSerializer):
    template = InvoiceTemplateRetrieveSerializer(read_only=True)
    items = InvoiceItemSerializer(many=True, read_only=True)
    total_paid = serializers.SerializerMethodField()
    pending_balance = serializers.SerializerMethodField()
    payment_status = serializers.SerializerMethodField()
    company_logo_url = serializers.SerializerMethodField()
    customer_name = serializers.SerializerMethodField()
    customer_document = serializers.SerializerMethodField()
    customer_address = serializers.SerializerMethodField()
    customer_phone = serializers.SerializerMethodField()
    payment_method = serializers.SerializerMethodField()
    amount_received = serializers.SerializerMethodField()
    change_amount = serializers.SerializerMethodField()
    sale_number = serializers.SerializerMethodField()
    origin_invoice_number = serializers.SerializerMethodField()
    note_concept_label = serializers.SerializerMethodField()
    fiscal_compliance_notice = serializers.SerializerMethodField()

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
            "origin_invoice",
            "origin_invoice_number",
            "note_concept",
            "note_concept_label",
            "adjustment_reason",
            "affects_inventory",
            "refunded_amount",
            "fiscal_compliance_notice",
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
            "company_city_snapshot",
            "company_receipt_footer_snapshot",
            "company_logo_url",
            "customer_name",
            "customer_document",
            "customer_address",
            "customer_phone",
            "payment_method",
            "amount_received",
            "change_amount",
            "sale_number",
            "items",
            "is_active",
            "created_at",
            "updated_at",
        )

    @extend_schema_field(OpenApiTypes.STR)
    def get_company_logo_url(self, obj):
        company = getattr(obj, "company", None)
        if company and getattr(company, "logo", None):
            request = self.context.get("request")
            return (
                request.build_absolute_uri(company.logo.url)
                if request
                else company.logo.url
            )
        return None

    @extend_schema_field(OpenApiTypes.STR)
    def get_customer_name(self, obj):
        sale = getattr(obj, "sale", None)
        if sale:
            if sale.customer:
                return (
                    sale.customer.business_name
                    or f"{sale.customer.first_name} {sale.customer.last_name}".strip()
                    or sale.customer.document_number
                )
            return "Consumidor Final"
        purchase = getattr(obj, "purchase", None)
        if purchase and getattr(purchase, "supplier", None):
            sup = purchase.supplier
            return (
                sup.business_name
                or f"{sup.first_name} {sup.last_name}".strip()
                or sup.document_number
            )
            return None

    def _sale_customer(self, obj):
        sale = getattr(obj, "sale", None)
        return getattr(sale, "customer", None) if sale else None

    @extend_schema_field(OpenApiTypes.STR)
    def get_customer_document(self, obj):
        customer = self._sale_customer(obj)
        if not customer:
            purchase = getattr(obj, "purchase", None)
            supplier = getattr(purchase, "supplier", None) if purchase else None
            if supplier:
                doc_type = getattr(supplier, "document_type", "") or ""
                doc_number = getattr(supplier, "document_number", "") or ""
                return f"{doc_type} {doc_number}".strip()
            return ""
        doc_type = customer.document_type or ""
        doc_number = customer.document_number or ""
        return f"{doc_type} {doc_number}".strip()

    @extend_schema_field(OpenApiTypes.STR)
    def get_customer_address(self, obj):
        customer = self._sale_customer(obj)
        if customer:
            return customer.address or ""
        purchase = getattr(obj, "purchase", None)
        supplier = getattr(purchase, "supplier", None) if purchase else None
        return getattr(supplier, "address", "") or "" if supplier else ""

    @extend_schema_field(OpenApiTypes.STR)
    def get_customer_phone(self, obj):
        customer = self._sale_customer(obj)
        if customer:
            return customer.mobile or customer.phone or ""
        purchase = getattr(obj, "purchase", None)
        supplier = getattr(purchase, "supplier", None) if purchase else None
        if not supplier:
            return ""
        return getattr(supplier, "mobile", None) or getattr(supplier, "phone", "") or ""

    @extend_schema_field(OpenApiTypes.STR)
    def get_payment_method(self, obj):
        sale = getattr(obj, "sale", None)
        if sale:
            return sale.payment_method or ""
        return ""

    @extend_schema_field(OpenApiTypes.STR)
    def get_amount_received(self, obj):
        sale = getattr(obj, "sale", None)
        if sale and sale.amount_received is not None:
            return str(sale.amount_received)
        return None

    @extend_schema_field(OpenApiTypes.STR)
    def get_change_amount(self, obj):
        sale = getattr(obj, "sale", None)
        if sale and sale.change_amount is not None:
            return str(sale.change_amount)
        return None

    @extend_schema_field(OpenApiTypes.STR)
    def get_sale_number(self, obj):
        sale = getattr(obj, "sale", None)
        return sale.sale_number if sale else ""

    @extend_schema_field(OpenApiTypes.STR)
    def get_origin_invoice_number(self, obj):
        orig = getattr(obj, "origin_invoice", None)
        return orig.invoice_number if orig else ""

    @extend_schema_field(OpenApiTypes.STR)
    def get_note_concept_label(self, obj):
        return obj.get_note_concept_display() if getattr(obj, "note_concept", "") else ""

    @extend_schema_field(OpenApiTypes.STR)
    def get_fiscal_compliance_notice(self, obj):
        if obj.document_type in (
            Invoice.DocumentType.CREDIT_NOTE,
            Invoice.DocumentType.DEBIT_NOTE,
        ):
            return (
                "Documento interno comercial/financiero. No equivale a validación "
                "electrónica DIAN (requiere XML UBL 2.1, firma digital y CUDE)."
            )
        return ""

    def _get_payment_info(self, obj):
        if not hasattr(obj, "_cached_payment_info"):
            from decimal import Decimal

            from django.db.models import Sum

            from apps.cash.models.payment import Payment

            paid = Decimal("0.00")
            if obj.purchase_id:
                from apps.purchases.selectors.purchase_selector import PurchaseSelector

                paid = PurchaseSelector.get_purchase_paid_total(
                    obj.purchase_id,
                    company_id=getattr(obj, "company_id", None),
                )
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


class NoteItemCreateSerializer(serializers.Serializer):
    product_id = serializers.IntegerField(required=False, allow_null=True, default=None)
    description = serializers.CharField(
        max_length=255, required=False, allow_blank=True, default=""
    )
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


class CreditNoteCreateSerializer(serializers.Serializer):
    origin_invoice_id = serializers.IntegerField(required=False, allow_null=True)
    reason = serializers.CharField(max_length=255, required=True, allow_blank=False)
    note_concept = serializers.ChoiceField(
        choices=Invoice.NoteConcept.choices,
        required=False,
        default=Invoice.NoteConcept.VALUE_DISCOUNT,
    )
    affects_inventory = serializers.BooleanField(required=False, default=False)
    refund = serializers.BooleanField(required=False, default=False)
    refund_method = serializers.ChoiceField(
        choices=PaymentMethod.choices,
        required=False,
        allow_null=True,
        default=None,
    )
    cash_session_id = serializers.IntegerField(
        required=False, allow_null=True, default=None
    )
    financial_account_id = serializers.IntegerField(
        required=False, allow_null=True, default=None
    )
    issue_date = serializers.DateField(required=False, allow_null=True, default=None)
    notes = serializers.CharField(
        required=False, allow_null=True, allow_blank=True, default=""
    )
    template_id = serializers.IntegerField(
        required=False, allow_null=True, default=None
    )
    items = NoteItemCreateSerializer(many=True, required=True, allow_empty=False)

    def to_dto(
        self,
        *,
        company_id: int | None = None,
        origin_invoice_id: int | None = None,
    ) -> CreditNoteCreateDTO:
        data = self.validated_data
        resolved_origin = (
            origin_invoice_id
            if origin_invoice_id is not None
            else data.get("origin_invoice_id")
        )
        if not resolved_origin:
            raise serializers.ValidationError(
                {"origin_invoice_id": "Debe indicar el documento de origen."}
            )
        items_dto = [
            NoteItemInputDTO(
                product_id=item.get("product_id"),
                description=(item.get("description") or "").strip(),
                quantity=item["quantity"],
                unit_price=item["unit_price"],
                discount=item.get("discount", Decimal("0.00")),
                tax=item.get("tax", Decimal("0.00")),
            )
            for item in data["items"]
        ]
        return CreditNoteCreateDTO(
            origin_invoice_id=int(resolved_origin),
            reason=data["reason"],
            note_concept=data.get("note_concept", Invoice.NoteConcept.VALUE_DISCOUNT),
            affects_inventory=bool(data.get("affects_inventory", False)),
            refund=bool(data.get("refund", False)),
            refund_method=data.get("refund_method"),
            cash_session_id=data.get("cash_session_id"),
            financial_account_id=data.get("financial_account_id"),
            issue_date=data.get("issue_date"),
            notes=data.get("notes"),
            template_id=data.get("template_id"),
            items=items_dto,
            company_id=company_id,
        )


class DebitNoteCreateSerializer(serializers.Serializer):
    origin_invoice_id = serializers.IntegerField(required=False, allow_null=True)
    reason = serializers.CharField(max_length=255, required=True, allow_blank=False)
    note_concept = serializers.ChoiceField(
        choices=Invoice.NoteConcept.choices,
        required=False,
        default=Invoice.NoteConcept.DEBIT_CHARGE,
    )
    issue_date = serializers.DateField(required=False, allow_null=True, default=None)
    notes = serializers.CharField(
        required=False, allow_null=True, allow_blank=True, default=""
    )
    template_id = serializers.IntegerField(
        required=False, allow_null=True, default=None
    )
    items = NoteItemCreateSerializer(many=True, required=True, allow_empty=False)

    def to_dto(
        self,
        *,
        company_id: int | None = None,
        origin_invoice_id: int | None = None,
    ) -> DebitNoteCreateDTO:
        data = self.validated_data
        resolved_origin = (
            origin_invoice_id
            if origin_invoice_id is not None
            else data.get("origin_invoice_id")
        )
        if not resolved_origin:
            raise serializers.ValidationError(
                {"origin_invoice_id": "Debe indicar el documento de origen."}
            )
        items_dto = [
            NoteItemInputDTO(
                product_id=item.get("product_id"),
                description=(item.get("description") or "").strip(),
                quantity=item["quantity"],
                unit_price=item["unit_price"],
                discount=item.get("discount", Decimal("0.00")),
                tax=item.get("tax", Decimal("0.00")),
            )
            for item in data["items"]
        ]
        return DebitNoteCreateDTO(
            origin_invoice_id=int(resolved_origin),
            reason=data["reason"],
            note_concept=data.get("note_concept", Invoice.NoteConcept.DEBIT_CHARGE),
            issue_date=data.get("issue_date"),
            notes=data.get("notes"),
            template_id=data.get("template_id"),
            items=items_dto,
            company_id=company_id,
        )

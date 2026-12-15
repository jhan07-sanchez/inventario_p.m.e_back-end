from rest_framework import serializers

from apps.invoices.dto.invoice_template_dto import (
    InvoiceTemplateCreateDTO,
    InvoiceTemplateUpdateDTO,
)
from apps.invoices.models import InvoiceTemplate


class InvoiceTemplateListSerializer(serializers.ModelSerializer):
    is_global = serializers.SerializerMethodField()

    class Meta:
        model = InvoiceTemplate
        fields = (
            "id",
            "company",
            "is_global",
            "name",
            "document_type",
            "is_default",
            "is_active",
            "created_at",
        )

    def get_is_global(self, obj) -> bool:
        return obj.company_id is None


class InvoiceTemplateRetrieveSerializer(serializers.ModelSerializer):
    is_global = serializers.SerializerMethodField()

    class Meta:
        model = InvoiceTemplate
        fields = (
            "id",
            "company",
            "is_global",
            "name",
            "document_type",
            "header_content",
            "body_content",
            "footer_content",
            "is_default",
            "is_active",
            "created_at",
            "updated_at",
        )

    def get_is_global(self, obj) -> bool:
        return obj.company_id is None


class InvoiceTemplateCreateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150, required=True)
    document_type = serializers.ChoiceField(
        choices=InvoiceTemplate.DocumentType.choices, required=True
    )
    header_content = serializers.CharField(
        required=False, allow_null=True, allow_blank=True
    )
    body_content = serializers.CharField(
        required=False, allow_null=True, allow_blank=True
    )
    footer_content = serializers.CharField(
        required=False, allow_null=True, allow_blank=True
    )
    is_default = serializers.BooleanField(required=False, default=False)

    def to_dto(self) -> InvoiceTemplateCreateDTO:
        validated_data = self.validated_data
        return InvoiceTemplateCreateDTO(
            name=validated_data["name"],
            document_type=validated_data["document_type"],
            header_content=validated_data.get("header_content"),
            body_content=validated_data.get("body_content"),
            footer_content=validated_data.get("footer_content"),
            is_default=validated_data.get("is_default", False),
        )


class InvoiceTemplateUpdateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150, required=False)
    header_content = serializers.CharField(
        required=False, allow_null=True, allow_blank=True
    )
    body_content = serializers.CharField(
        required=False, allow_null=True, allow_blank=True
    )
    footer_content = serializers.CharField(
        required=False, allow_null=True, allow_blank=True
    )
    is_default = serializers.BooleanField(required=False)

    def to_dto(self) -> InvoiceTemplateUpdateDTO:
        validated_data = self.validated_data
        return InvoiceTemplateUpdateDTO(
            name=validated_data.get("name"),
            header_content=validated_data.get("header_content"),
            body_content=validated_data.get("body_content"),
            footer_content=validated_data.get("footer_content"),
            is_default=validated_data.get("is_default"),
        )


class InvoiceTemplatePreviewSerializer(serializers.Serializer):
    """
    Serializer para solicitar una vista previa de la plantilla
    con datos de muestra personalizados opcionales.
    """

    sample_data = serializers.DictField(
        required=False,
        allow_null=True,
        help_text="Datos personalizados de ejemplo para renderizar la plantilla.",
    )


class InvoiceTemplatePreviewDraftSerializer(serializers.Serializer):
    """
    Serializer para previsualizar un borrador no persistido desde el editor visual.
    """

    document_type = serializers.ChoiceField(
        choices=InvoiceTemplate.DocumentType.choices, required=True
    )
    name = serializers.CharField(max_length=150, required=False, default="Vista Previa")
    header_content = serializers.CharField(
        required=False, allow_null=True, allow_blank=True, default=""
    )
    body_content = serializers.CharField(
        required=False, allow_null=True, allow_blank=True, default=""
    )
    footer_content = serializers.CharField(
        required=False, allow_null=True, allow_blank=True, default=""
    )
    sample_data = serializers.DictField(
        required=False,
        allow_null=True,
    )


class InvoiceTemplatePreviewResponseSerializer(serializers.Serializer):
    """
    Serializer de respuesta para la vista previa de la plantilla.
    """

    template_id = serializers.IntegerField(allow_null=True)
    name = serializers.CharField()
    document_type = serializers.CharField()
    rendered_header = serializers.CharField()
    rendered_body = serializers.CharField()
    rendered_footer = serializers.CharField()
    full_html = serializers.CharField()

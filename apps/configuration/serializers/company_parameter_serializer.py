import re

from django.core.exceptions import ValidationError as DjangoValidationError
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from apps.configuration.dto import (
    CompanyParameterBulkItemDto,
    CompanyParameterCreateDto,
    CompanyParameterUpdateDto,
)
from apps.configuration.models import CompanyParameter


class CompanyParameterSerializer(serializers.ModelSerializer):
    """
    Serializer de lectura para representar la información completa
    de un parámetro de empresa, incluyendo su valor tipado y metadatos de herencia.
    """

    typed_value = serializers.SerializerMethodField()
    company_name = serializers.SerializerMethodField()

    class Meta:
        model = CompanyParameter
        fields = (
            "id_parameter",
            "company",
            "company_name",
            "key",
            "value",
            "data_type",
            "category",
            "description",
            "is_active",
            "typed_value",
            "created_at",
            "updated_at",
        )

    @extend_schema_field(OpenApiTypes.ANY)
    def get_typed_value(self, obj: CompanyParameter):
        """Convierte el valor almacenado al tipo nativo de Python."""
        try:
            from apps.configuration.services.global_parameter_service import (
                GlobalParameterService,
            )

            return GlobalParameterService.cast_value(obj.value, obj.data_type)
        except Exception:
            return obj.value

    def get_company_name(self, obj: CompanyParameter) -> str:
        """Retorna el nombre comercial o razón social de la empresa."""
        company = getattr(obj, "company", None)
        if company:
            return getattr(company, "trade_name", None) or getattr(
                company, "business_name", f"Empresa #{company.pk}"
            )
        return ""


class CompanyParameterCreateSerializer(serializers.Serializer):
    """
    Serializer de escritura para la creación de parámetros empresariales
    con validaciones estrictas de formato, tipo y unicidad contextual.
    """

    key = serializers.CharField(
        max_length=100,
        required=True,
        help_text="Clave única del parámetro dentro de la empresa (ej. DEFAULT_TAX_RATE).",
    )
    value = serializers.CharField(
        required=True,
        help_text="Valor a configurar para la empresa.",
    )
    data_type = serializers.ChoiceField(
        choices=CompanyParameter.DataType.choices,
        required=True,
        help_text="Tipo de dato para validación y conversión.",
    )
    category = serializers.CharField(
        max_length=50,
        required=False,
        allow_blank=True,
        default="",
        help_text="Categoría funcional (FISCAL, MONETARY, INVENTORY, etc.).",
    )
    description = serializers.CharField(
        max_length=1000,
        required=False,
        allow_blank=True,
        default="",
        help_text="Descripción o propósito del parámetro.",
    )

    def validate_key(self, value: str) -> str:
        """Normaliza y valida el formato de la clave."""
        norm_key = value.strip().upper()
        if not re.match(r"^[A-Z0-9_]+$", norm_key):
            raise serializers.ValidationError(
                "La clave solo puede contener letras mayúsculas, números y guiones bajos."
            )
        return norm_key

    def validate(self, attrs: dict) -> dict:
        """Valida la compatibilidad del valor con el tipo de dato y reglas del catálogo."""
        from apps.configuration.services.company_parameter_service import (
            CompanyParameterService,
        )

        try:
            CompanyParameterService.validate_against_catalog(
                attrs["key"], attrs["value"], attrs["data_type"]
            )
        except DjangoValidationError as exc:
            msg = exc.messages[0] if hasattr(exc, "messages") else str(exc)
            raise serializers.ValidationError({"value": msg})

        return attrs

    def to_dto(self, company_id: int) -> CompanyParameterCreateDto:
        """Convierte los datos validados en un DTO de creación."""
        v = self.validated_data
        return CompanyParameterCreateDto(
            company_id=company_id,
            key=v["key"],
            value=v["value"],
            data_type=v["data_type"],
            category=v.get("category", ""),
            description=v.get("description", ""),
        )


class CompanyParameterUpdateSerializer(serializers.Serializer):
    """
    Serializer para la actualización parcial o completa de un parámetro empresarial.
    """

    value = serializers.CharField(
        required=False,
        allow_null=True,
        help_text="Nuevo valor del parámetro.",
    )
    data_type = serializers.ChoiceField(
        choices=CompanyParameter.DataType.choices,
        required=False,
        allow_null=True,
        help_text="Nuevo tipo de dato.",
    )
    category = serializers.CharField(
        max_length=50,
        required=False,
        allow_null=True,
        allow_blank=True,
        help_text="Nueva categoría funcional.",
    )
    description = serializers.CharField(
        max_length=1000,
        required=False,
        allow_null=True,
        allow_blank=True,
        help_text="Nueva descripción.",
    )

    def validate(self, attrs: dict) -> dict:
        """Valida la compatibilidad cruzada valor-tipo de dato."""
        val = attrs.get("value")
        dt = attrs.get("data_type")
        instance = getattr(self, "instance", None)

        target_dt = dt if dt is not None else (instance.data_type if instance else None)
        target_val = val if val is not None else (instance.value if instance else None)

        if target_dt is not None and target_val is not None:
            from apps.configuration.services.company_parameter_service import (
                CompanyParameterService,
            )

            try:
                if instance is not None:
                    CompanyParameterService.validate_against_catalog(
                        instance.key, target_val, target_dt
                    )
                else:
                    CompanyParameterService.validate_value_by_data_type(
                        target_val, target_dt
                    )
            except DjangoValidationError as exc:
                msg = exc.messages[0] if hasattr(exc, "messages") else str(exc)
                raise serializers.ValidationError({"value": msg})

        return attrs

    def to_dto(self) -> CompanyParameterUpdateDto:
        """Convierte los datos validados en un DTO de actualización."""
        v = self.validated_data
        return CompanyParameterUpdateDto(
            value=v.get("value"),
            data_type=v.get("data_type"),
            category=v.get("category"),
            description=v.get("description"),
        )


class CompanyParameterBulkItemSerializer(serializers.Serializer):
    """
    Serializer para un elemento individual dentro de una operación de guardado masivo.
    """

    key = serializers.CharField(
        max_length=100,
        required=True,
        help_text="Clave del parámetro.",
    )
    value = serializers.CharField(
        required=True,
        allow_blank=True,
        help_text="Valor a guardar.",
    )
    data_type = serializers.ChoiceField(
        choices=CompanyParameter.DataType.choices,
        required=False,
        allow_null=True,
        help_text="Tipo de dato (opcional, se infiere del catálogo si no se envía).",
    )
    category = serializers.CharField(
        max_length=50,
        required=False,
        allow_null=True,
        allow_blank=True,
        help_text="Categoría funcional (opcional).",
    )
    description = serializers.CharField(
        max_length=1000,
        required=False,
        allow_null=True,
        allow_blank=True,
        help_text="Descripción (opcional).",
    )

    def validate_key(self, value: str) -> str:
        """Normaliza la clave."""
        norm_key = value.strip().upper()
        if not re.match(r"^[A-Z0-9_]+$", norm_key):
            raise serializers.ValidationError(
                "La clave solo puede contener letras mayúsculas, números y guiones bajos."
            )
        return norm_key

    def validate(self, attrs: dict) -> dict:
        """Valida que el valor sea compatible con el tipo de dato esperado."""
        from apps.configuration.constants import COMPANY_PARAMETERS_CATALOG

        key = attrs["key"]
        cat_entry = COMPANY_PARAMETERS_CATALOG.get(key, {})
        target_dt = (
            attrs.get("data_type")
            or cat_entry.get("data_type")
            or CompanyParameter.DataType.STRING
        )

        try:
            from apps.configuration.services.company_parameter_service import (
                CompanyParameterService,
            )

            CompanyParameterService.validate_against_catalog(
                key, attrs["value"], target_dt
            )
        except DjangoValidationError as exc:
            msg = exc.messages[0] if hasattr(exc, "messages") else str(exc)
            raise serializers.ValidationError({"value": msg})

        return attrs


class CompanyParameterBulkSerializer(serializers.Serializer):
    """
    Serializer para operaciones de guardado masivo por categoría.
    Recibe una lista de parámetros a guardar o actualizar en una sola transacción.
    """

    items = CompanyParameterBulkItemSerializer(
        many=True,
        help_text="Lista de parámetros a guardar o actualizar masivamente.",
    )

    def validate_items(self, value):
        """Verifica que la lista no esté vacía."""
        if not value:
            raise serializers.ValidationError(
                "Debe enviar al menos un parámetro para guardar."
            )
        return value

    def to_dto_list(self):
        """Convierte los datos validados en una lista de DTOs de bulk."""
        items_data = self.validated_data.get("items", [])
        return [
            CompanyParameterBulkItemDto(
                key=item["key"],
                value=item["value"],
                data_type=item.get("data_type"),
                category=item.get("category"),
                description=item.get("description"),
            )
            for item in items_data
        ]

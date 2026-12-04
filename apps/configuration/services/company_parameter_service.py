import logging
import re
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from django.core.exceptions import ValidationError
from django.db import transaction

from apps.company_info.models import CompanyInfo
from apps.configuration.constants import (
    CATEGORY_METADATA,
    COMPANY_PARAMETERS_CATALOG,
    ParameterCategory,
)
from apps.configuration.dto import (
    CompanyParameterBulkItemDto,
    CompanyParameterCreateDto,
    CompanyParameterUpdateDto,
)
from apps.configuration.models import CompanyParameter, ConfigurationAudit
from apps.configuration.selectors.company_parameter_selector import (
    CompanyParameterSelector,
)
from apps.configuration.services.configuration_cache_service import (
    ConfigurationCacheService,
)
from apps.configuration.services.global_parameter_service import (
    GlobalParameterService,
)
from apps.core.services.base_service import BaseService

if TYPE_CHECKING:
    from apps.users.models import User

logger = logging.getLogger(__name__)


class CompanyParameterService(BaseService[CompanyParameter]):
    """
    Servicio centralizado para la resolución y gestión de configuraciones empresariales (Multi-Tenant).
    Implementa resolución jerárquica con fallback:
      1. Parámetro activo de la Empresa (CompanyParameter).
      2. Parámetro activo Global del SaaS (GlobalParameter).
      3. Valor predeterminado del Catálogo Central del ERP.
      4. Valor default especificado en la llamada.
    """

    KEY_PATTERN = re.compile(r"^[A-Z0-9_]+$")

    # Claves operativas no sensibles seguras para exponer a cualquier usuario autenticado de la empresa
    OPERATIONAL_KEYS = (
        "ALLOW_NEGATIVE_STOCK",
        "STOCK_VALIDATION_ENABLED",
        "ALLOW_CUSTOMER_CREDIT",
        "REQUIRE_CUSTOMER_ON_SALE",
        "DEFAULT_TAX_RATE",
        "DEFAULT_CURRENCY",
        "CURRENCY_SYMBOL",
        "DECIMAL_PLACES",
        "ROUNDING_MODE",
        "DEFAULT_DISCOUNT",
        "MAX_DISCOUNT_PERCENTAGE",
        "DEFAULT_PAYMENT_METHOD",
        "ALLOW_MULTIPLE_PAYMENT_METHODS",
    )

    def __init__(self):
        super().__init__(CompanyParameter)

    # ──────────────────────────────────────────────────────────────────────────
    # MÉTODOS DE CASTING Y VALIDACIÓN DE TIPOS
    # ──────────────────────────────────────────────────────────────────────────

    @staticmethod
    def validate_value_by_data_type(value: Any, data_type: str) -> None:
        """
        Valida que el valor coincida de forma estricta con el tipo de dato esperado.
        Reutiliza la lógica robusta de GlobalParameterService.
        """
        GlobalParameterService.validate_value_by_data_type(value, data_type)

    @staticmethod
    def cast_value(value: Any, data_type: str) -> Any:
        """
        Convierte el valor textual o nativo al tipo correspondiente de Python.
        """
        return GlobalParameterService.cast_value(value, data_type)

    # ──────────────────────────────────────────────────────────────────────────
    # RESOLUCIÓN JERÁRQUICA CON FALLBACK
    # ──────────────────────────────────────────────────────────────────────────

    @classmethod
    def get_typed_value(
        cls,
        key: str,
        company_id: Optional[int] = None,
        default: Any = None,
    ) -> Any:
        """
        Resuelve el valor tipado para una clave de configuración respetando
        la jerarquía Multi-Tenant:
          1. Parámetro activo particular de la empresa (`CompanyParameter`).
          2. Parámetro global del sistema (`GlobalParameter`).
          3. Catálogo estándar del ERP (`COMPANY_PARAMETERS_CATALOG`).
          4. Parámetro `default` provisto.
        """
        if not key:
            return default

        norm_key = key.strip().upper()

        normalized_company_id = None
        if company_id is not None and not isinstance(company_id, bool):
            if isinstance(company_id, int):
                normalized_company_id = company_id
            elif isinstance(company_id, str) and company_id.strip().isdigit():
                normalized_company_id = int(company_id.strip())

        # 1. Si se proporciona company_id válido, buscar parámetro activo de esa empresa
        if normalized_company_id is not None:
            param = CompanyParameterSelector.get_by_company_and_key(
                company_id=normalized_company_id, key=norm_key, include_deleted=False
            )
            if param and param.is_active:
                return cls.cast_value(param.value, param.data_type)

        # 2. Fallback explícito: Parámetro global activo de plataforma
        global_val = GlobalParameterService.get_typed_value(
            norm_key, default=None
        )
        if global_val is not None:
            return global_val

        # 3. Fallback a catálogo empresarial predefinido
        cat_entry = COMPANY_PARAMETERS_CATALOG.get(norm_key)
        if cat_entry is not None:
            return cls.cast_value(cat_entry["default"], cat_entry["data_type"])

        # 4. Retornar default provisto
        return default

    @classmethod
    def get_company_configuration_summary(
        cls,
        company_id: int,
    ) -> Dict[str, Any]:
        """
        Retorna la configuración completa y categorizada para una empresa.
        Para cada parámetro del catálogo, indica si el valor es propio/personalizado
        o si está siendo heredado de la configuración global o predeterminada.
        """
        company = CompanyInfo.objects.filter(pk=company_id).first()
        if not company:
            raise ValidationError(f"La empresa con ID {company_id} no existe.")

        # Obtener todos los parámetros personalizados activos de la empresa
        custom_params = {
            p.key: p
            for p in CompanyParameterSelector.get_by_company(
                company_id=company_id, include_deleted=False
            )
        }

        # Construir resumen organizado por categorías
        categories_dict: Dict[str, List[Dict[str, Any]]] = {}

        for cat_key, meta in CATEGORY_METADATA.items():
            categories_dict[cat_key] = []

        for key, cat_item in COMPANY_PARAMETERS_CATALOG.items():
            category = cat_item.get("category", ParameterCategory.GENERAL)
            if category not in categories_dict:
                categories_dict[category] = []

            custom_record = custom_params.get(key)
            is_customized = custom_record is not None and custom_record.is_active

            # Resolver valor heredado (global o default de catálogo)
            global_typed = GlobalParameterService.get_typed_value(
                key, default=None
            )
            default_val = cat_item["default"]
            inherited_val = (
                str(global_typed) if global_typed is not None else default_val
            )

            if is_customized:
                raw_value = custom_record.value
                data_type = custom_record.data_type
                description = custom_record.description or cat_item.get(
                    "description", ""
                )
            else:
                raw_value = inherited_val
                data_type = cat_item.get("data_type", "STRING")
                description = cat_item.get("description", "")

            typed_value = cls.cast_value(raw_value, data_type)

            param_payload = {
                "id": custom_record.pk if custom_record else None,
                "key": key,
                "label": cat_item.get("label", key),
                "description": description,
                "category": category,
                "data_type": data_type,
                "input_type": cat_item.get("input_type", "text"),
                "options": cat_item.get("options", []),
                "min": cat_item.get("min"),
                "max": cat_item.get("max"),
                "step": cat_item.get("step"),
                "raw_value": str(raw_value),
                "typed_value": typed_value,
                "is_customized": is_customized,
                "inherited_value": inherited_val,
                "default_value": default_val,
            }

            categories_dict[category].append(param_payload)

        # Enriquecer con metadatos de categoría para el frontend
        result_categories = []
        for cat_key, params_list in categories_dict.items():
            meta = CATEGORY_METADATA.get(
                cat_key,
                {
                    "label": cat_key.capitalize(),
                    "icon": "fas fa-cog",
                    "description": "",
                    "order": 99,
                },
            )
            result_categories.append(
                {
                    "category": cat_key,
                    "label": meta["label"],
                    "icon": meta["icon"],
                    "description": meta["description"],
                    "order": meta["order"],
                    "parameters": params_list,
                }
            )

        result_categories.sort(key=lambda c: c["order"])

        return {
            "company_id": company.pk,
            "business_name": company.business_name,
            "trade_name": company.trade_name,
            "tax_id": company.tax_id,
            "categories": result_categories,
        }

    @classmethod
    def get_operational_parameters(cls, company_id: int) -> Dict[str, Any]:
        """
        Retorna un diccionario con los valores tipados de los parámetros operativos
        no sensibles de la empresa activa (para POS, ventas, inventario y facturación).
        """
        company = CompanyInfo.objects.filter(pk=company_id, is_active=True).first()
        if not company:
            raise ValidationError(
                f"No se encontró una empresa activa con ID {company_id}."
            )

        return {
            key: cls.get_typed_value(key, company_id=company.pk)
            for key in cls.OPERATIONAL_KEYS
        }

    # ──────────────────────────────────────────────────────────────────────────
    # OPERACIONES TRANSACCIONALES CON AUDITORÍA E INVALIDACIÓN DE CACHÉ
    # ──────────────────────────────────────────────────────────────────────────

    @classmethod
    @transaction.atomic
    def create_parameter(
        cls,
        dto: CompanyParameterCreateDto,
        user: Optional["User"] = None,
    ) -> CompanyParameter:
        """
        Crea un nuevo parámetro personalizado para una empresa, validando:
          - Existencia y estado de la empresa.
          - Formato de clave único en la empresa.
          - Tipo de dato y compatibilidad del valor.
        Registra la auditoría y programa la invalidación de caché post-commit.
        """
        company = CompanyInfo.objects.filter(
            pk=dto.company_id, is_active=True
        ).first()
        if not company:
            raise ValidationError(
                f"No se encontró una empresa activa con ID {dto.company_id}."
            )

        norm_key = dto.key.strip().upper()
        if not cls.KEY_PATTERN.match(norm_key):
            raise ValidationError(
                "La clave del parámetro solo puede contener letras mayúsculas, números y guiones bajos."
            )

        # Si ya existe un registro para esta empresa y clave
        existing = CompanyParameter.all_objects.filter(
            company_id=company.pk, key=norm_key
        ).first()
        if existing:
            if existing.is_active:
                raise ValidationError(
                    f"El parámetro '{norm_key}' ya se encuentra configurado para esta empresa."
                )
            # Si existía previamente pero estaba desactivado lógicamente, se reactiva con el nuevo valor
            existing.value = str(dto.value).strip()
            existing.data_type = dto.data_type
            existing.category = dto.category.strip().upper()
            existing.description = dto.description or ""
            existing.is_active = True
            existing.deleted_at = None
            cls.validate_value_by_data_type(existing.value, existing.data_type)
            existing.full_clean()
            existing.save()

            ConfigurationAudit.objects.create(
                company=company,
                company_parameter=existing,
                parameter_key=norm_key,
                action=ConfigurationAudit.Action.RESTORE,
                user=user,
                old_value=None,
                new_value=existing.value,
                reason="Reactivación de parámetro con nuevo valor.",
            )
            ConfigurationCacheService.invalidate_company_parameter(
                company.pk, norm_key
            )
            return existing

        cls.validate_value_by_data_type(dto.value, dto.data_type)

        category = dto.category.strip().upper() if dto.category else ""
        if not category and norm_key in COMPANY_PARAMETERS_CATALOG:
            category = COMPANY_PARAMETERS_CATALOG[norm_key].get(
                "category", ParameterCategory.GENERAL
            )

        parameter = CompanyParameter.objects.create(
            company=company,
            key=norm_key,
            value=str(dto.value).strip(),
            data_type=dto.data_type,
            category=category or ParameterCategory.GENERAL,
            description=dto.description or "",
        )

        ConfigurationAudit.objects.create(
            company=company,
            company_parameter=parameter,
            parameter_key=parameter.key,
            action=ConfigurationAudit.Action.CREATE,
            user=user,
            old_value=None,
            new_value=parameter.value,
            reason="Personalización inicial del parámetro para la empresa.",
        )

        ConfigurationCacheService.invalidate_company_parameter(
            company.pk, norm_key
        )
        return parameter

    @classmethod
    @transaction.atomic
    def update_parameter(
        cls,
        parameter: CompanyParameter,
        dto: CompanyParameterUpdateDto,
        user: Optional["User"] = None,
    ) -> CompanyParameter:
        """
        Actualiza los valores de un parámetro empresarial existente, validando
        tipado cruzado y registrando auditoría e invalidación de caché.
        """
        old_value = parameter.value
        old_data_type = parameter.data_type
        old_category = parameter.category

        new_value = (
            str(dto.value).strip() if dto.value is not None else parameter.value
        )
        new_data_type = (
            dto.data_type if dto.data_type is not None else parameter.data_type
        )
        new_category = (
            dto.category.strip().upper()
            if dto.category is not None
            else parameter.category
        )
        new_description = (
            dto.description
            if dto.description is not None
            else parameter.description
        )

        cls.validate_value_by_data_type(new_value, new_data_type)

        has_changes = (
            new_value != old_value
            or new_data_type != old_data_type
            or new_category != old_category
            or new_description != parameter.description
        )

        if not has_changes:
            return parameter

        parameter.value = new_value
        parameter.data_type = new_data_type
        parameter.category = new_category
        parameter.description = new_description
        parameter.full_clean()
        parameter.save()

        # Auditoría de actualización
        reason = "Actualización de configuración empresarial."
        if new_value != old_value:
            reason = f"Actualización de valor de '{old_value}' a '{new_value}'."

        ConfigurationAudit.objects.create(
            company=parameter.company,
            company_parameter=parameter,
            parameter_key=parameter.key,
            action=ConfigurationAudit.Action.UPDATE,
            user=user,
            old_value=old_value,
            new_value=new_value,
            reason=reason,
        )

        ConfigurationCacheService.invalidate_company_parameter(
            parameter.company_id, parameter.key
        )
        return parameter

    @classmethod
    @transaction.atomic
    def deactivate_parameter(
        cls,
        parameter: CompanyParameter,
        user: Optional["User"] = None,
    ) -> None:
        """
        Desactiva lógicamente un parámetro empresarial (borrado lógico),
        permitiendo que el sistema retome de inmediato el valor global heredado.
        """
        if not parameter.is_active:
            return

        old_val = parameter.value
        cls().delete(parameter)

        ConfigurationAudit.objects.create(
            company=parameter.company,
            company_parameter=parameter,
            parameter_key=parameter.key,
            action=ConfigurationAudit.Action.DEACTIVATE,
            user=user,
            old_value=old_val,
            new_value=None,
            reason="Desactivación de parámetro personalizado (retoma valor global).",
        )

        ConfigurationCacheService.invalidate_company_parameter(
            parameter.company_id, parameter.key
        )

    @classmethod
    @transaction.atomic
    def restore_parameter(
        cls,
        parameter: CompanyParameter,
        user: Optional["User"] = None,
    ) -> CompanyParameter:
        """
        Restaura un parámetro empresarial previamente desactivado.
        """
        if parameter.is_active:
            return parameter

        restored = cls().restore(parameter)

        ConfigurationAudit.objects.create(
            company=restored.company,
            company_parameter=restored,
            parameter_key=restored.key,
            action=ConfigurationAudit.Action.RESTORE,
            user=user,
            old_value=None,
            new_value=restored.value,
            reason="Restauración de parámetro personalizado de la empresa.",
        )

        ConfigurationCacheService.invalidate_company_parameter(
            restored.company_id, restored.key
        )
        return restored

    @classmethod
    @transaction.atomic
    def reset_to_default(
        cls,
        company_id: int,
        key: str,
        user: Optional["User"] = None,
    ) -> None:
        """
        Restablece un parámetro al valor global/predeterminado.
        Si la empresa tenía un parámetro personalizado activo, lo desactiva lógicamente.
        """
        norm_key = key.strip().upper()
        existing = CompanyParameterSelector.get_by_company_and_key(
            company_id=company_id, key=norm_key, include_deleted=False
        )
        if existing:
            cls.deactivate_parameter(existing, user=user)
        else:
            # Ya está en default; invalidar caché por precaución
            ConfigurationCacheService.invalidate_company_parameter(
                company_id, norm_key
            )

    @classmethod
    @transaction.atomic
    def bulk_save_category(
        cls,
        company_id: int,
        items: List[CompanyParameterBulkItemDto],
        user: Optional["User"] = None,
    ) -> List[CompanyParameter]:
        """
        Guarda o actualiza de forma masiva múltiples parámetros de una empresa
        dentro de una única transacción atómica.
        """
        company = CompanyInfo.objects.filter(
            pk=company_id, is_active=True
        ).first()
        if not company:
            raise ValidationError(
                f"No se encontró una empresa activa con ID {company_id}."
            )

        saved_parameters = []

        for item in items:
            norm_key = item.key.strip().upper()
            cat_entry = COMPANY_PARAMETERS_CATALOG.get(norm_key, {})

            data_type = (
                item.data_type
                or cat_entry.get("data_type")
                or CompanyParameter.DataType.STRING
            )
            category = (
                item.category
                or cat_entry.get("category")
                or ParameterCategory.GENERAL
            )
            description = item.description or cat_entry.get("description", "")

            # Buscar si existe en la BD
            existing = CompanyParameter.all_objects.filter(
                company_id=company.pk, key=norm_key
            ).first()

            if existing:
                updated = cls.update_parameter(
                    existing,
                    CompanyParameterUpdateDto(
                        value=item.value,
                        data_type=data_type,
                        category=category,
                        description=description,
                    ),
                    user=user,
                )
                if not updated.is_active:
                    updated = cls.restore_parameter(updated, user=user)
                saved_parameters.append(updated)
            else:
                created = cls.create_parameter(
                    CompanyParameterCreateDto(
                        company_id=company.pk,
                        key=norm_key,
                        value=item.value,
                        data_type=data_type,
                        category=category,
                        description=description,
                    ),
                    user=user,
                )
                saved_parameters.append(created)

        ConfigurationCacheService.invalidate_all_company_parameters(company.pk)
        return saved_parameters

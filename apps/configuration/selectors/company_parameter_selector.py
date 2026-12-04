from typing import Optional

from django.db.models import QuerySet
from django.shortcuts import get_object_or_404

from apps.configuration.models import CompanyParameter
from apps.configuration.services.configuration_cache_service import (
    ConfigurationCacheService,
)
from apps.core.selectors.base_selector import BaseSelector


class CompanyParameterSelector(BaseSelector[CompanyParameter]):
    """
    Selector encargado de las consultas de solo lectura para los parámetros de empresa.
    Garantiza aislamiento por tenant, optimización de consultas e integración con caché.
    """

    def __init__(self):
        super().__init__(CompanyParameter)

    def get_queryset(
        self,
        company_id: Optional[int] = None,
        include_deleted: bool = False,
    ) -> QuerySet[CompanyParameter]:
        """
        Retorna el queryset base con aislamiento por empresa.
        """
        qs = super().get_queryset(include_deleted=include_deleted)
        if company_id is not None:
            qs = qs.filter(company_id=company_id)
        return qs.select_related("company").order_by("category", "key")

    @classmethod
    def get_by_company(
        cls,
        company_id: int,
        category: Optional[str] = None,
        include_deleted: bool = False,
    ) -> QuerySet[CompanyParameter]:
        """
        Retorna todos los parámetros configurados para una empresa,
        con filtro opcional por categoría.
        """
        qs = cls().get_queryset(
            company_id=company_id, include_deleted=include_deleted
        )
        if category:
            qs = qs.filter(category=category.strip().upper())
        return qs

    @classmethod
    def get_by_company_and_key(
        cls,
        company_id: int,
        key: str,
        include_deleted: bool = False,
    ) -> Optional[CompanyParameter]:
        """
        Obtiene un parámetro específico de empresa por su clave.
        Aprovecha la caché aislada para lecturas frecuentes de alto rendimiento.
        """
        if not company_id or not key:
            return None

        norm_key = key.strip().upper()

        # Solo leemos de caché si consultamos registros activos no eliminados
        if not include_deleted:
            cached = ConfigurationCacheService.get_company_parameter(
                company_id, norm_key
            )
            if cached is not None:
                return cached

        qs = cls().get_queryset(
            company_id=company_id, include_deleted=include_deleted
        )
        param = qs.filter(key=norm_key).first()

        if param and param.is_active and not include_deleted:
            ConfigurationCacheService.set_company_parameter(
                company_id, norm_key, param
            )

        return param

    @classmethod
    def get_by_id(
        cls,
        param_id: int,
        company_id: Optional[int] = None,
        include_deleted: bool = False,
        allow_all: bool = False,
    ) -> CompanyParameter:
        """
        Obtiene un parámetro por su ID con verificación estricta de pertenencia a empresa (Fail-Closed).
        """
        if company_id is None and not allow_all:
            qs = CompanyParameter.objects.none()
        else:
            qs = cls().get_queryset(
                company_id=company_id, include_deleted=include_deleted
            )
        return get_object_or_404(qs, pk=param_id)

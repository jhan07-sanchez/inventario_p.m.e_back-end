from typing import Optional

from django.db.models import QuerySet
from django.shortcuts import get_object_or_404

from apps.configuration.models import ConfigurationAudit
from apps.core.selectors.base_selector import BaseSelector


class ConfigurationAuditSelector(BaseSelector[ConfigurationAudit]):
    """
    Selector encargado de las consultas relacionadas
    con la auditoría de configuración, con aislamiento multi-tenant.
    """

    def __init__(self):
        super().__init__(ConfigurationAudit)

    def get_queryset(
        self,
        include_deleted: bool = False,
        company_id: Optional[int] = None,
        allow_all: bool = False,
    ) -> QuerySet[ConfigurationAudit]:
        """
        Retorna el queryset base de auditorías optimizando
        las relaciones con el usuario, empresa y parámetro, aplicando aislamiento tenant.
        """
        qs = (
            super()
            .get_queryset(include_deleted=include_deleted)
            .select_related("user", "company", "parameter", "company_parameter")
            .order_by("-created_at")
        )
        if company_id is not None:
            qs = qs.filter(company_id=company_id)
        elif not allow_all:
            qs = qs.filter(company__isnull=True)
        return qs

    @staticmethod
    def get_audits(
        company_id: Optional[int] = None,
        allow_all: bool = False,
    ) -> QuerySet[ConfigurationAudit]:
        """Retorna los registros de auditoría aislados por empresa (o globales para superadmin)."""
        return ConfigurationAuditSelector().get_queryset(
            company_id=company_id,
            allow_all=allow_all,
        )

    @staticmethod
    def get_audit_by_id(
        audit_id: int,
        company_id: Optional[int] = None,
        allow_all: bool = False,
    ) -> ConfigurationAudit:
        """Obtiene un registro de auditoría por su ID dentro del ámbito autorizado."""
        return get_object_or_404(
            ConfigurationAuditSelector().get_queryset(
                company_id=company_id,
                allow_all=allow_all,
            ),
            pk=audit_id,
        )

    @staticmethod
    def get_audits_by_parameter(
        parameter_id: int,
        company_id: Optional[int] = None,
        allow_all: bool = False,
    ) -> QuerySet[ConfigurationAudit]:
        """Retorna el historial de un parámetro específico dentro del ámbito autorizado."""
        return (
            ConfigurationAuditSelector()
            .get_queryset(company_id=company_id, allow_all=allow_all)
            .filter(parameter_id=parameter_id)
        )

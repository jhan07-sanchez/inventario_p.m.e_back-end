from django.core.cache import cache
from django.db.models import Q, QuerySet
from django.shortcuts import get_object_or_404

from apps.core.selectors.base_selector import BaseSelector
from apps.invoices.models import InvoiceTemplate


class InvoiceTemplateSelector(BaseSelector[InvoiceTemplate]):
    """
    Selector encargado de las consultas de plantillas de facturas.
    """

    def __init__(self):
        super().__init__(InvoiceTemplate)

    def get_queryset(
        self,
        include_deleted: bool = False,
        company_id: int | None = None,
        include_global: bool = False,
        allow_all: bool = False,
    ) -> QuerySet[InvoiceTemplate]:
        qs = super().get_queryset(
            include_deleted=include_deleted,
        )
        if company_id is not None:
            if include_global:
                qs = qs.filter(Q(company_id=company_id) | Q(company__isnull=True))
            else:
                qs = qs.filter(company_id=company_id)
        elif not allow_all:
            qs = qs.filter(company__isnull=True)
        return qs.order_by("-is_default", "name")

    @staticmethod
    def get_templates(
        company_id: int | None = None,
        include_global: bool = False,
        allow_all: bool = False,
    ) -> QuerySet[InvoiceTemplate]:
        return InvoiceTemplateSelector().get_queryset(
            company_id=company_id,
            include_global=include_global,
            allow_all=allow_all,
        )

    @staticmethod
    def get_by_id(
        template_id: int,
        include_deleted: bool = False,
        company_id: int | None = None,
        include_global: bool = False,
        allow_all: bool = True,
    ) -> InvoiceTemplate:
        return get_object_or_404(
            InvoiceTemplateSelector().get_queryset(
                include_deleted=include_deleted,
                company_id=company_id,
                include_global=include_global,
                allow_all=allow_all,
            ),
            id=template_id,
        )

    @staticmethod
    def get_default_template(
        document_type: str, company_id: int | None = None
    ) -> InvoiceTemplate | None:
        """
        Retorna la plantilla por defecto para un tipo de documento dentro de la empresa
        (o plantilla global del sistema, nunca de otra empresa).
        """
        if not company_id:
            from apps.core.context import get_current_company_id

            company_id = get_current_company_id()

        cache_key = (
            f"invoice_default_template_{company_id}_{document_type}"
            if company_id
            else f"invoice_default_template_{document_type}"
        )
        cached_val = cache.get(cache_key)

        if cached_val is not None:
            return cached_val

        qs = (
            InvoiceTemplateSelector()
            .get_queryset(allow_all=True)
            .filter(document_type=document_type, is_active=True, is_default=True)
        )
        if company_id:
            val = qs.filter(company_id=company_id).first()
            if not val:
                val = qs.filter(company__isnull=True).first()
        else:
            val = qs.filter(company__isnull=True).first()

        cache.set(cache_key, val, timeout=3600)  # 1 hora
        return val

    @staticmethod
    def resolve_active_template(
        document_type: str, company_id: int | None = None
    ) -> InvoiceTemplate | None:
        """
        Resuelve la plantilla activa para un tipo documental y empresa.

        Orden: default de la empresa → activa de la empresa → default global
        → activa global. Nunca retorna plantillas de otra empresa.
        """
        if not company_id:
            from apps.core.context import get_current_company_id

            company_id = get_current_company_id()

        default = InvoiceTemplateSelector.get_default_template(
            document_type, company_id=company_id
        )
        if default is not None:
            return default

        qs = (
            InvoiceTemplateSelector()
            .get_queryset(allow_all=True)
            .filter(document_type=document_type, is_active=True)
            .order_by("-is_default", "name")
        )
        if company_id:
            company_template = qs.filter(company_id=company_id).first()
            if company_template is not None:
                return company_template
            return qs.filter(company__isnull=True).first()
        return qs.filter(company__isnull=True).first()

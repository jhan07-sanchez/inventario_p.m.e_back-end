from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.filters import OrderingFilter, SearchFilter

from apps.configuration.docs import (
    configuration_audit_detail_schema,
    configuration_audit_list_schema,
)
from apps.configuration.models import ConfigurationAudit
from apps.configuration.selectors import ConfigurationAuditSelector
from apps.configuration.serializers import ConfigurationAuditSerializer
from apps.core.security import HasPermission
from apps.core.views.base_viewset import BaseReadOnlyViewSet
from apps.users.permissions import IsAuthenticatedAndActive


class ConfigurationAuditViewSet(BaseReadOnlyViewSet):
    """
    ViewSet de solo lectura para consultar el historial de cambios de configuración,
    estrictamente aislado por empresa activa (Multi-Tenant).
    No permite crear, editar ni borrar registros manualmente.
    """

    queryset = ConfigurationAudit.objects.none()
    permission_classes = [IsAuthenticatedAndActive, HasPermission("settings.view")]

    # Filtros y búsquedas para el frontend
    filter_backends = [SearchFilter, OrderingFilter, DjangoFilterBackend]
    search_fields = ["parameter_key", "user__first_name", "user__last_name", "reason"]
    filterset_fields = ["action", "parameter", "parameter_key"]
    ordering_fields = ["created_at", "parameter_key", "action"]

    def get_queryset(self):
        company_id = self.get_company_id(self.request)
        is_superuser = bool(getattr(self.request.user, "is_superuser", False))

        if company_id is not None:
            return ConfigurationAuditSelector.get_audits(
                company_id=company_id,
                allow_all=False,
            )

        if is_superuser:
            return ConfigurationAuditSelector.get_audits(
                company_id=None,
                allow_all=True,
            )

        return ConfigurationAudit.objects.none()

    def get_serializer_class(self):
        return ConfigurationAuditSerializer

    @configuration_audit_list_schema
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    @configuration_audit_detail_schema
    def retrieve(self, request, *args, **kwargs):
        return super().retrieve(request, *args, **kwargs)

from django.conf import settings
from django.db import models

from apps.configuration.models.global_parameter import GlobalParameter
from apps.core.models.active_model import ActiveModel


class ConfigurationAudit(ActiveModel):
    """
    Modelo para auditar los cambios de negocio en la configuración.
    Guarda el valor anterior y el nuevo valor para trazabilidad,
    tanto a nivel global de plataforma como particular por empresa.
    """

    class Action(models.TextChoices):
        CREATE = "CREATE", "Creación"
        UPDATE = "UPDATE", "Actualización"
        DEACTIVATE = "DEACTIVATE", "Desactivación"
        RESTORE = "RESTORE", "Restauración"

    company = models.ForeignKey(
        "company_info.CompanyInfo",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="configuration_audits",
        verbose_name="Empresa",
        help_text="Empresa dentro de cuyo contexto se realizó el cambio (nulo si es global).",
        db_index=True,
    )
    parameter = models.ForeignKey(
        GlobalParameter,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="audits",
        verbose_name="Parámetro Global Modificado",
    )
    company_parameter = models.ForeignKey(
        "configuration.CompanyParameter",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="audits",
        verbose_name="Parámetro Empresarial Modificado",
    )
    parameter_key = models.CharField(
        max_length=100,
        verbose_name="Clave del Parámetro",
        help_text="Se guarda la clave si el parámetro es eliminado físicamente en el futuro.",
        db_index=True,
    )
    action = models.CharField(
        max_length=20,
        choices=Action.choices,
        default=Action.UPDATE,
        verbose_name="Acción Realizada",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="configuration_audits",
        verbose_name="Usuario que realizó el cambio",
    )
    old_value = models.TextField(
        blank=True,
        null=True,
        verbose_name="Valor Anterior",
        help_text="Valor del parámetro antes del cambio.",
    )
    new_value = models.TextField(
        blank=True,
        null=True,
        verbose_name="Valor Nuevo",
        help_text="Valor del parámetro después del cambio.",
    )
    reason = models.CharField(
        max_length=255,
        blank=True,
        default="",
        verbose_name="Motivo del Cambio",
        help_text="Opcional: por qué se realizó este cambio.",
    )

    class Meta:
        db_table = "configuration_audits"
        verbose_name = "Auditoría de Configuración"
        verbose_name_plural = "Auditorías de Configuración"
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["company", "-created_at"],
                name="idx_cfg_audit_comp_created",
            ),
            models.Index(
                fields=["parameter_key"],
                name="idx_cfg_audit_param_key",
            ),
        ]

    def __str__(self) -> str:
        ctx = f"Empresa #{self.company_id}" if self.company_id else "Global"
        return f"[{ctx}] {self.action} - {self.parameter_key} por {self.user} el {self.created_at}"

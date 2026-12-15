from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.core.models.base_model import BaseModel


def _default_expires_at():
    return timezone.now() + timedelta(hours=24)


class IdempotencyKey(BaseModel):
    """
    Registro transaccional en base de datos para garantizar idempotencia HTTP
    mediante el encabezado `Idempotency-Key` en operaciones financieras y de inventario.

    Aislado por `(company_scope, user, scope, idempotency_key)` para evitar
    colisiones o inferencias entre empresas y usuarios distintos.
    """

    class Status(models.TextChoices):
        IN_PROGRESS = "IN_PROGRESS", "En progreso"
        COMPLETED = "COMPLETED", "Completada"
        FAILED = "FAILED", "Fallida"

    id = models.BigAutoField(primary_key=True, verbose_name="ID")

    company = models.ForeignKey(
        "company_info.CompanyInfo",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="idempotency_keys",
        verbose_name="Empresa",
    )

    company_scope = models.CharField(
        max_length=32,
        db_index=True,
        verbose_name="Ámbito empresarial",
        help_text="ID de empresa en texto o 'global' para unicidad determinística en SQL.",
    )

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="idempotency_keys",
        verbose_name="Usuario",
    )

    scope = models.CharField(
        max_length=80,
        verbose_name="Operación / Scope",
        help_text="Identificador funcional del endpoint o acción (ej: sales.create).",
    )

    idempotency_key = models.CharField(
        max_length=128,
        verbose_name="Clave de Idempotencia",
    )

    request_method = models.CharField(
        max_length=10,
        verbose_name="Método HTTP",
    )

    request_path = models.CharField(
        max_length=255,
        verbose_name="Ruta",
    )

    request_hash = models.CharField(
        max_length=64,
        verbose_name="Hash SHA-256 de petición",
    )

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.IN_PROGRESS,
        db_index=True,
        verbose_name="Estado",
    )

    response_status = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        verbose_name="Código HTTP almacenado",
    )

    response_body = models.JSONField(
        null=True,
        blank=True,
        verbose_name="Respuesta almacenada",
    )

    expires_at = models.DateTimeField(
        default=_default_expires_at,
        db_index=True,
        verbose_name="Fecha de expiración",
    )

    class Meta:
        db_table = "core_idempotency_keys"
        verbose_name = "Clave de Idempotencia"
        verbose_name_plural = "Claves de Idempotencia"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["company_scope", "user", "scope", "idempotency_key"],
                name="uq_idempotency_comp_user_scope_key",
            ),
        ]
        indexes = [
            models.Index(
                fields=["company_scope", "expires_at"],
                name="idx_idem_comp_exp",
            ),
        ]

    def __str__(self) -> str:
        return f"[{self.company_scope}] {self.scope}:{self.idempotency_key} ({self.status})"

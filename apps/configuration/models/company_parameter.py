from django.db import models
from simple_history.models import HistoricalRecords

from apps.configuration.models.global_parameter import GlobalParameter
from apps.core.models.active_model import ActiveModel


class CompanyParameter(ActiveModel):
    """
    Modelo representativo de los parámetros de configuración particulares de una Empresa (Tenant).
    Permite que cada organización configure sus reglas fiscales, monetarias, comerciales,
    de inventario y preferencias operativas de forma aislada e independiente.
    """

    DataType = GlobalParameter.DataType

    id_parameter = models.BigAutoField(
        primary_key=True,
        verbose_name="ID",
    )
    company = models.ForeignKey(
        "company_info.CompanyInfo",
        on_delete=models.CASCADE,
        related_name="company_parameters",
        verbose_name="Empresa",
        help_text="Organización a la que pertenece esta configuración particular.",
        db_index=True,
    )
    key = models.CharField(
        max_length=100,
        db_index=True,
        verbose_name="Clave",
        help_text="Identificador único del parámetro dentro de la empresa (ej. DEFAULT_TAX_RATE).",
    )
    value = models.TextField(
        verbose_name="Valor",
        help_text="Valor configurado para la empresa, serializado como texto compatible con data_type.",
    )
    data_type = models.CharField(
        max_length=20,
        choices=DataType.choices,
        default=DataType.STRING,
        verbose_name="Tipo de dato",
        help_text="Tipo de dato para la conversión y validación del valor.",
    )
    category = models.CharField(
        max_length=50,
        db_index=True,
        verbose_name="Categoría",
        help_text="Categoría funcional del parámetro (FISCAL, MONETARY, INVENTORY, etc.).",
    )
    description = models.TextField(
        blank=True,
        null=True,
        default="",
        verbose_name="Descripción",
        help_text="Descripción o propósito específico del parámetro para la empresa.",
    )

    history = HistoricalRecords()

    class Meta:
        db_table = "company_parameters"
        verbose_name = "Parámetro de Empresa"
        verbose_name_plural = "Parámetros de Empresa"
        ordering = ["category", "key"]

        constraints = [
            models.UniqueConstraint(
                fields=["company", "key"],
                name="uq_company_parameter_company_key",
            ),
        ]

        indexes = [
            models.Index(
                fields=["company", "category"],
                name="idx_company_param_comp_cat",
            ),
            models.Index(
                fields=["company", "is_active"],
                name="idx_company_param_comp_act",
            ),
            models.Index(
                fields=["key"],
                name="idx_company_param_key",
            ),
        ]

    def clean(self) -> None:
        """
        Valida que el valor sea compatible con el tipo de dato y normaliza la clave.
        """
        super().clean()
        if self.key:
            self.key = self.key.strip().upper()
        if self.value is not None and self.data_type:
            from apps.configuration.services.global_parameter_service import (
                GlobalParameterService,
            )

            GlobalParameterService.validate_value_by_data_type(
                self.value, self.data_type
            )

    def __str__(self) -> str:
        """Retorna una representación legible del parámetro empresarial."""
        company_name = getattr(self.company, "trade_name", None) or getattr(
            self.company, "business_name", f"Empresa #{self.company_id}"
        )
        return f"[{company_name}] {self.key} = {self.value}"

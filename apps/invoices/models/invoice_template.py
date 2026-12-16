from django.db import models
from simple_history.models import HistoricalRecords

from apps.core.models.tenant_model import TenantModel


class InvoiceTemplate(TenantModel):
    """
    Modelo que representa una plantilla documental para
    la generación de facturas u otros documentos empresariales.
    """

    # Excepción justificada: Permite company_id NULL para plantillas globales del sistema base
    company = models.ForeignKey(
        "company_info.CompanyInfo",
        on_delete=models.PROTECT,
        related_name="%(app_label)s_%(class)s_set",
        verbose_name="Empresa",
        help_text="Organización / Empresa a la que pertenece este registro.",
        null=True,
        blank=True,
        db_index=True,
    )

    class DocumentType(models.TextChoices):
        PURCHASE_INVOICE = "PURCHASE_INVOICE", "Factura de Compra"
        SALE_INVOICE = "SALE_INVOICE", "Factura de Venta"
        POS_TICKET = "POS_TICKET", "Ticket POS"
        CREDIT_NOTE = "CREDIT_NOTE", "Nota Crédito"
        DEBIT_NOTE = "DEBIT_NOTE", "Nota Débito"

    name = models.CharField(
        max_length=150,
        verbose_name="Nombre de la plantilla",
        help_text="Ej: Plantilla estándar de Factura de Venta",
    )

    document_type = models.CharField(
        max_length=50,
        choices=DocumentType.choices,
        verbose_name="Tipo de documento",
    )

    header_content = models.TextField(
        blank=True,
        null=True,
        verbose_name="Contenido del encabezado",
        help_text="Contenido en formato texto o HTML para el encabezado.",
    )

    body_content = models.TextField(
        blank=True,
        null=True,
        verbose_name="Contenido del cuerpo",
        help_text="Contenido HTML para el cuerpo (ej. tabla de productos con variables dinámicas).",
    )

    footer_content = models.TextField(
        blank=True,
        null=True,
        verbose_name="Contenido del pie de página",
        help_text="Contenido en formato texto o HTML para el pie de página.",
    )

    is_default = models.BooleanField(
        default=False,
        verbose_name="Plantilla por defecto",
        help_text="Indica si es la plantilla principal para el tipo de documento especificado.",
    )

    history = HistoricalRecords()

    class Meta:
        db_table = "invoice_templates"
        verbose_name = "Plantilla de Factura"
        verbose_name_plural = "Plantillas de Factura"
        ordering = ["-is_default", "name"]

        indexes = [
            models.Index(
                fields=["company", "document_type"], name="inv_tmpl_comp_type_idx"
            ),
            models.Index(
                fields=["document_type", "is_active"], name="inv_tmpl_type_active_idx"
            ),
        ]

        constraints = [
            models.UniqueConstraint(
                fields=["company", "document_type"],
                condition=models.Q(is_default=True, is_active=True),
                name="unique_default_tmpl_company",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.get_document_type_display()})"

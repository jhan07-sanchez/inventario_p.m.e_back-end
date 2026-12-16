from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from simple_history.models import HistoricalRecords

from apps.core.models.tenant_model import TenantModel
from apps.invoices.models.invoice_template import InvoiceTemplate


class Invoice(TenantModel):
    """
    Modelo que representa una factura o documento empresarial (compra/venta)
    y notas de ajuste financiero/comercial (Notas Crédito y Notas Débito).
    """

    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Borrador"
        ISSUED = "ISSUED", "Emitida"
        CANCELLED = "CANCELLED", "Anulada"

    class DocumentType(models.TextChoices):
        PURCHASE_INVOICE = "PURCHASE_INVOICE", "Factura de Compra"
        SALE_INVOICE = "SALE_INVOICE", "Factura de Venta"
        POS_TICKET = "POS_TICKET", "Ticket POS"
        CREDIT_NOTE = "CREDIT_NOTE", "Nota Crédito"
        DEBIT_NOTE = "DEBIT_NOTE", "Nota Débito"

    class NoteConcept(models.TextChoices):
        PARTIAL_RETURN = "PARTIAL_RETURN", "Devolución parcial"
        FULL_RETURN = "FULL_RETURN", "Devolución total"
        VALUE_DISCOUNT = "VALUE_DISCOUNT", "Descuento o rebaja de valor"
        PRICE_CORRECTION = "PRICE_CORRECTION", "Corrección de precio o cantidad"
        TAX_ADJUSTMENT = "TAX_ADJUSTMENT", "Ajuste de impuestos"
        DEBIT_CHARGE = "DEBIT_CHARGE", "Cargo adicional / incremento"
        INTEREST_CHARGE = "INTEREST_CHARGE", "Intereses o gastos"
        OTHER = "OTHER", "Otro ajuste"

    invoice_number = models.CharField(
        max_length=50,
        db_index=True,
        verbose_name="Número de Factura",
    )

    document_type = models.CharField(
        max_length=50,
        choices=DocumentType.choices,
        verbose_name="Tipo de documento",
    )

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.DRAFT,
        verbose_name="Estado de la factura",
    )

    issue_date = models.DateField(
        null=True,
        blank=True,
        verbose_name="Fecha de emisión",
    )

    due_date = models.DateField(
        null=True,
        blank=True,
        verbose_name="Fecha de vencimiento",
    )

    template = models.ForeignKey(
        InvoiceTemplate,
        on_delete=models.PROTECT,
        related_name="invoices",
        verbose_name="Plantilla documental",
    )

    purchase = models.ForeignKey(
        "purchases.Purchase",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="invoices",
        verbose_name="Compra relacionada",
    )

    sale = models.ForeignKey(
        "sales.Sale",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="invoices",
        verbose_name="Venta relacionada",
    )

    origin_invoice = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="adjustment_notes",
        verbose_name="Documento origen",
        help_text="Factura o ticket original ajustado por una Nota Crédito o Nota Débito.",
    )

    adjustment_reason = models.CharField(
        max_length=255,
        blank=True,
        default="",
        verbose_name="Motivo de ajuste",
    )

    note_concept = models.CharField(
        max_length=40,
        choices=NoteConcept.choices,
        blank=True,
        default="",
        verbose_name="Concepto de nota",
    )

    affects_inventory = models.BooleanField(
        default=False,
        verbose_name="Afecta inventario",
    )

    refunded_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
        verbose_name="Monto reembolsado",
        help_text="Importe efectivamente devuelto al tercero por tesorería/caja desde esta nota crédito.",
    )

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_invoices",
        verbose_name="Usuario emisor",
    )

    subtotal = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
        verbose_name="Subtotal",
    )

    discount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
        verbose_name="Descuento",
    )

    tax = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
        verbose_name="Impuestos",
    )

    total = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
        verbose_name="Total",
    )

    notes = models.TextField(
        blank=True,
        null=True,
        verbose_name="Observaciones",
    )

    # --- Snapshots Históricos de Empresa ---
    # Para cumplir requerimientos legales, la factura congela los datos
    # de la empresa al momento de su emisión.
    company_name_snapshot = models.CharField(
        max_length=200,
        blank=True,
        default="",
        verbose_name="Nombre Empresa (Snapshot)",
    )

    company_tax_id_snapshot = models.CharField(
        max_length=30,
        blank=True,
        default="",
        verbose_name="NIT Empresa (Snapshot)",
    )

    company_address_snapshot = models.CharField(
        max_length=255,
        blank=True,
        default="",
        verbose_name="Dirección Empresa (Snapshot)",
    )

    company_phone_snapshot = models.CharField(
        max_length=30,
        blank=True,
        default="",
        verbose_name="Teléfono Empresa (Snapshot)",
    )

    company_email_snapshot = models.EmailField(
        max_length=254,
        blank=True,
        default="",
        verbose_name="Correo Empresa (Snapshot)",
    )

    company_city_snapshot = models.CharField(
        max_length=100,
        blank=True,
        default="",
        verbose_name="Ciudad Empresa (Snapshot)",
    )

    company_receipt_footer_snapshot = models.TextField(
        blank=True,
        default="",
        verbose_name="Pie de Ticket Empresa (Snapshot)",
    )

    history = HistoricalRecords()

    class Meta:
        db_table = "invoices"
        verbose_name = "Factura"
        verbose_name_plural = "Facturas"
        ordering = ["-created_at"]

        indexes = [
            models.Index(fields=["company", "status"], name="inv_comp_status_idx"),
            models.Index(
                fields=["company", "invoice_number"], name="inv_comp_number_idx"
            ),
            models.Index(fields=["invoice_number"], name="invoice_number_idx"),
            models.Index(fields=["status"], name="invoice_status_idx"),
            models.Index(
                fields=["document_type", "status"], name="invoice_type_status_idx"
            ),
            models.Index(fields=["purchase"], name="invoice_purchase_idx"),
            models.Index(fields=["sale"], name="invoice_sale_idx"),
            models.Index(fields=["origin_invoice"], name="invoice_origin_idx"),
        ]

        constraints = [
            models.UniqueConstraint(
                fields=["company", "invoice_number"],
                name="unique_invoice_number_per_company",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(purchase__isnull=False, sale__isnull=True)
                    | models.Q(purchase__isnull=True, sale__isnull=False)
                ),
                name="invoice_exactly_one_origin",
            ),
            models.CheckConstraint(
                condition=(
                    ~models.Q(
                        document_type__in=["CREDIT_NOTE", "DEBIT_NOTE"]
                    )
                    | models.Q(origin_invoice__isnull=False)
                ),
                name="invoice_note_requires_origin",
            ),
        ]

    def __str__(self) -> str:
        return f"Factura {self.invoice_number} ({self.get_status_display()})"

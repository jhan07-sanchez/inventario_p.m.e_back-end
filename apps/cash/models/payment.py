from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import models
from simple_history.models import HistoricalRecords

from apps.core.enums import PaymentMethod, PaymentStatus
from apps.core.models.active_model import ActiveModel
from apps.sales.models.sale import Sale


class Payment(ActiveModel):
    """
    Modelo que representa el pago real de una transacción.
    Permite pagos divididos (varios Payments por Sale) y diferentes métodos de pago.
    """

    # Fuente única de verdad centralizada en apps.core.enums
    PaymentMethod = PaymentMethod
    PaymentStatus = PaymentStatus

    id_payment = models.BigAutoField(
        primary_key=True,
        verbose_name="ID",
    )

    sale = models.ForeignKey(
        Sale,
        on_delete=models.PROTECT,
        related_name="payments",
        null=True,
        blank=True,
        verbose_name="Venta Asociada",
    )

    purchase = models.ForeignKey(
        "purchases.Purchase",
        on_delete=models.PROTECT,
        related_name="payments",
        null=True,
        blank=True,
        verbose_name="Compra Asociada",
        help_text="Orden de compra a la que se aplica este pago o egreso.",
    )

    amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
        verbose_name="Monto",
    )

    payment_method = models.CharField(
        max_length=20,
        choices=PaymentMethod.choices,
        default=PaymentMethod.CASH,
        verbose_name="Método de Pago",
    )

    status = models.CharField(
        max_length=20,
        choices=PaymentStatus.choices,
        default=PaymentStatus.COMPLETED,
        db_index=True,
        verbose_name="Estado",
    )

    reference = models.CharField(
        max_length=100,
        blank=True,
        default="",
        verbose_name="Referencia/Voucher",
        help_text="Nro. de transacción, voucher de tarjeta, etc.",
    )

    notes = models.TextField(
        blank=True,
        default="",
        verbose_name="Notas",
    )

    history = HistoricalRecords()

    class Meta:
        db_table = "payments"
        verbose_name = "Pago"
        verbose_name_plural = "Pagos"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["sale"]),
            models.Index(fields=["purchase"]),
            models.Index(fields=["purchase", "status"], name="idx_pay_purch_status"),
            models.Index(fields=["payment_method"]),
            models.Index(fields=["status"]),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount__gt=Decimal("0.00")),
                name="check_payment_amount_positive",
            ),
        ]

    def __str__(self) -> str:
        return f"Pago {self.id_payment} - {self.get_payment_method_display()} - ${self.amount}"

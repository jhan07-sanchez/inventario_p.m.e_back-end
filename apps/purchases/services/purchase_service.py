import logging
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.core.exceptions.custom_exceptions import (
    InvalidPurchaseStateException,
    InvalidPurchaseTransitionException,
    ProductInactiveException,
    PurchaseHasNoDetailsException,
    SupplierInactiveException,
)
from apps.core.security.services.dashboard_metrics_service import (
    DashboardMetricsService,
)
from apps.core.services.base_service import BaseService
from apps.inventory.services.inventory_service import InventoryService
from apps.products.models import Product
from apps.purchases.dto.purchase_dto import PurchaseCreateDTO, PurchaseUpdateDTO
from apps.purchases.models import Purchase, PurchaseDetail
from apps.suppliers.models import Supplier

logger = logging.getLogger(__name__)


def _supplier_display_name(supplier) -> str:
    if not supplier:
        return "Proveedor"
    business = getattr(supplier, "business_name", "") or ""
    if business.strip():
        return business.strip()
    full = f"{getattr(supplier, 'first_name', '')} {getattr(supplier, 'last_name', '')}".strip()
    return full or "Proveedor"


class PurchaseService(BaseService[Purchase]):
    """
    Servicio encargado de la lógica de negocio de compras.
    Centraliza la creación de la cabecera y el detalle en una misma transacción.
    """

    def __init__(self):
        super().__init__(Purchase)

    @staticmethod
    @transaction.atomic
    def create_purchase(dto: PurchaseCreateDTO) -> Purchase:
        """
        Crea una nueva compra y sus detalles a partir del DTO.
        """

        company_id = getattr(dto, "company_id", None)
        if not company_id:
            from apps.core.context import get_current_company_id

            company_id = get_current_company_id()

        try:
            supplier = Supplier.objects.get(pk=dto.supplier_id)
        except Supplier.DoesNotExist:
            raise ValidationError("El proveedor seleccionado no existe.")

        if not supplier.is_active:
            raise SupplierInactiveException()

        # Validar aislamiento multi-tenant del proveedor
        if company_id is not None and getattr(supplier, "company_id", None) is not None:
            if supplier.company_id != company_id:
                raise ValidationError(
                    "El proveedor seleccionado pertenece a otra empresa."
                )
        elif not company_id and getattr(supplier, "company_id", None):
            company_id = supplier.company_id

        # Crear la cabecera
        purchase = Purchase.objects.create(
            company_id=company_id,
            supplier=supplier,
            issue_date=dto.issue_date or timezone.now().date(),
            notes=dto.notes,
            status=Purchase.Status.DRAFT,
            subtotal=Decimal("0.00"),
            total=Decimal("0.00"),
        )

        subtotal_sum = Decimal("0.00")
        total_sum = Decimal("0.00")

        # Fetch all products at once to avoid N+1 queries scoped to company
        product_ids = [d.product_id for d in dto.details]
        prod_qs = Product.objects.filter(pk__in=product_ids)
        if company_id:
            prod_qs = prod_qs.filter(company_id=company_id)
        products_map = {p.id_product: p for p in prod_qs}

        from apps.configuration.services.monetary_service import MonetaryService

        rounding_ctx = MonetaryService.get_rounding_context(company_id)
        dec_places = rounding_ctx.get("DECIMAL_PLACES")
        round_mode = rounding_ctx.get("ROUNDING_MODE")

        # Crear los detalles
        for detail_dto in dto.details:
            product = products_map.get(detail_dto.product_id)
            if not product:
                raise ValidationError(
                    f"El producto con ID {detail_dto.product_id} no existe."
                )

            if not product.is_active:
                raise ProductInactiveException(
                    f"El producto {product.name} se encuentra inactivo."
                )

            if detail_dto.quantity <= Decimal("0.00"):
                raise ValidationError("La cantidad del detalle debe ser mayor a cero.")

            if detail_dto.unit_price < Decimal("0.00"):
                raise ValidationError("El precio unitario no puede ser negativo.")

            subtotal_line = MonetaryService.round_amount(
                detail_dto.quantity * detail_dto.unit_price,
                company_id=company_id,
                decimal_places=dec_places,
                rounding_mode=round_mode,
            )

            PurchaseDetail.objects.create(
                purchase=purchase,
                product=product,
                quantity=detail_dto.quantity,
                unit_price=detail_dto.unit_price,
                subtotal=subtotal_line,
            )

            subtotal_sum += subtotal_line
            total_sum += subtotal_line

        # Actualizar totales
        purchase.subtotal = MonetaryService.round_amount(
            subtotal_sum,
            company_id=company_id,
            decimal_places=dec_places,
            rounding_mode=round_mode,
        )
        purchase.total = MonetaryService.round_amount(
            total_sum,
            company_id=company_id,
            decimal_places=dec_places,
            rounding_mode=round_mode,
        )
        purchase.save(update_fields=["subtotal", "total", "updated_at"])

        DashboardMetricsService.invalidate_purchases_cache(
            company_id=getattr(purchase, "company_id", None)
        )

        try:
            from apps.notifications.services import NotificationService

            NotificationService().notify_purchase_registered(
                purchase_number=str(getattr(purchase, "purchase_number", purchase.pk)),
                total_amount=float(purchase.total),
                supplier_name=_supplier_display_name(purchase.supplier),
                company_id=getattr(purchase, "company_id", None),
                origin_id=str(purchase.pk),
            )
        except Exception:
            logger.warning(
                "Error al enviar notificación de creación de compra #%s.",
                purchase.pk,
                exc_info=True,
            )

        return purchase

    @staticmethod
    @transaction.atomic
    def update_purchase(purchase: Purchase, dto: PurchaseUpdateDTO) -> Purchase:
        """
        Actualiza los campos permitidos de la cabecera de una compra.
        Solo permitido en estado DRAFT.
        """
        purchase = Purchase.objects.select_for_update().get(pk=purchase.pk)
        if purchase.status != Purchase.Status.DRAFT:
            raise InvalidPurchaseStateException(
                "Solo se pueden actualizar compras en estado Borrador (DRAFT)."
            )

        if dto.issue_date is not None:
            purchase.issue_date = dto.issue_date

        if dto.notes is not None:
            purchase.notes = dto.notes

        purchase.save(update_fields=["issue_date", "notes", "updated_at"])
        return purchase

    @staticmethod
    @transaction.atomic
    def confirm_purchase(purchase: Purchase) -> Purchase:
        """
        Transición de DRAFT a PENDING.
        """
        purchase = (
            Purchase.objects.select_for_update()
            .select_related("supplier")
            .get(pk=purchase.pk)
        )
        if purchase.status != Purchase.Status.DRAFT:
            raise InvalidPurchaseTransitionException(
                "Solo las compras en Borrador pueden ser confirmadas."
            )

        if not purchase.details.exists():
            raise PurchaseHasNoDetailsException()

        purchase.status = Purchase.Status.PENDING
        purchase.save(update_fields=["status", "updated_at"])

        DashboardMetricsService.invalidate_purchases_cache(
            company_id=getattr(purchase, "company_id", None)
        )

        try:
            from apps.notifications.services import NotificationService

            NotificationService().notify_purchase_registered(
                purchase_number=str(getattr(purchase, "purchase_number", purchase.pk)),
                total_amount=float(purchase.total),
                supplier_name=_supplier_display_name(purchase.supplier),
                company_id=getattr(purchase, "company_id", None),
                origin_id=str(purchase.pk),
            )
        except Exception:
            logger.warning(
                "Error al enviar notificación de confirmación de compra #%s.",
                purchase.pk,
                exc_info=True,
            )

        return purchase

    @staticmethod
    @transaction.atomic
    def receive_purchase(purchase: Purchase, user=None) -> Purchase:
        """
        Transición de PENDING a RECEIVED.
        Registra la entrada en el inventario para cada detalle.
        """
        purchase = Purchase.objects.select_for_update().get(pk=purchase.pk)
        if purchase.status != Purchase.Status.PENDING:
            raise InvalidPurchaseTransitionException(
                "Solo las compras Pendientes pueden ser recibidas."
            )

        details = purchase.details.select_related("product__inventory").all()
        if not details:
            raise PurchaseHasNoDetailsException()

        # Lock inventories in order to prevent deadlocks
        inventory_ids = [
            detail.product.inventory.pk
            for detail in details
            if hasattr(detail.product, "inventory")
        ]
        if inventory_ids:
            from apps.inventory.models import Inventory

            list(
                Inventory.objects.filter(pk__in=inventory_ids)
                .select_for_update()
                .order_by("pk")
            )

        for detail in details:
            # Obtener el inventario del producto
            if not hasattr(detail.product, "inventory"):
                raise ValidationError(
                    f"El producto {detail.product.code} no tiene un registro de inventario configurado."
                )

            inventory = detail.product.inventory

            # Registrar entrada en el inventario
            entry_data = {
                "quantity": detail.quantity,
                "reference": f"Compra #{purchase.id_purchase}",
                "notes": f"Entrada por recepción de orden de compra #{purchase.id_purchase}",
                "supplier_id": purchase.supplier_id,
            }

            InventoryService.register_entry(
                inventory=inventory, data=entry_data, user=user
            )

        purchase.status = Purchase.Status.RECEIVED
        purchase.save(update_fields=["status", "updated_at"])

        DashboardMetricsService.invalidate_purchases_cache(
            company_id=getattr(purchase, "company_id", None)
        )
        DashboardMetricsService.invalidate_inventory_cache(
            company_id=getattr(purchase, "company_id", None)
        )

        return purchase

    @staticmethod
    @transaction.atomic
    def complete_purchase(purchase: Purchase) -> Purchase:
        """
        Transición de RECEIVED a COMPLETED.
        Además genera y emite automáticamente la factura de compra asociada.
        """
        purchase = (
            Purchase.objects.select_for_update()
            .select_related("supplier")
            .get(pk=purchase.pk)
        )
        if purchase.status != Purchase.Status.RECEIVED:
            raise InvalidPurchaseTransitionException(
                "Solo las compras Recibidas pueden ser completadas."
            )

        purchase.status = Purchase.Status.COMPLETED
        purchase.save(update_fields=["status", "updated_at"])

        # --- Generación de Factura Automática ---
        from django.utils import timezone

        from apps.configuration.services.company_parameter_service import (
            CompanyParameterService,
        )
        from apps.invoices.dto.invoice_dto import InvoiceCreateDTO, InvoiceItemCreateDTO
        from apps.invoices.models import Invoice, InvoiceTemplate
        from apps.invoices.selectors.invoice_template_selector import (
            InvoiceTemplateSelector,
        )
        from apps.invoices.services.invoice_service import InvoiceService

        template = InvoiceTemplateSelector.resolve_active_template(
            InvoiceTemplate.DocumentType.PURCHASE_INVOICE,
            company_id=purchase.company_id,
        )

        if not template:
            raise ValidationError(
                "No existe una plantilla de factura de compra activa para la empresa. "
                "Por favor configure una plantilla en el módulo de facturación antes de procesar compras."
            )

        invoice_prefix = (
            str(
                CompanyParameterService.get_typed_value(
                    "INVOICE_PREFIX",
                    company_id=purchase.company_id,
                    default="FAC",
                )
                or "FAC"
            )
            .strip()
            .upper()
        )

        # Preparar DTO para la factura
        items_dto = [
            InvoiceItemCreateDTO(
                product_id=detail.product_id,
                quantity=detail.quantity,
                unit_price=detail.unit_price,
            )
            for detail in purchase.details.all()
        ]

        invoice_dto = InvoiceCreateDTO(
            document_type=Invoice.DocumentType.PURCHASE_INVOICE,
            template_id=template.id,
            invoice_number=f"{invoice_prefix}-CMP-{purchase.id_purchase:06d}",
            issue_date=timezone.now().date(),
            purchase_id=purchase.pk,
            notes=f"Factura generada automáticamente por compra #{purchase.id_purchase}",
            items=items_dto,
        )

        # Crear y emitir la factura
        invoice = InvoiceService.create_invoice(invoice_dto)
        InvoiceService.issue_invoice(invoice)

        DashboardMetricsService.invalidate_purchases_cache(
            company_id=getattr(purchase, "company_id", None)
        )

        try:
            from apps.notifications.services import NotificationService

            NotificationService().notify_purchase_registered(
                purchase_number=str(getattr(purchase, "purchase_number", purchase.pk)),
                total_amount=float(purchase.total),
                supplier_name=_supplier_display_name(purchase.supplier),
                company_id=getattr(purchase, "company_id", None),
                origin_id=str(purchase.pk),
            )
        except Exception:
            logger.warning(
                "Error al enviar notificación de compra completada #%s.",
                purchase.pk,
                exc_info=True,
            )

        return purchase

    @staticmethod
    @transaction.atomic
    def cancel_purchase(purchase: Purchase) -> Purchase:
        """
        Cancela la compra.
        Solo se permite cancelar compras que no hayan sido recibidas.
        """
        purchase = Purchase.objects.select_for_update().get(pk=purchase.pk)
        if purchase.status not in [Purchase.Status.DRAFT, Purchase.Status.PENDING]:
            raise InvalidPurchaseTransitionException(
                "No se puede cancelar una compra que ya ha sido recibida o completada."
            )

        from apps.cash.models.payment import Payment
        from apps.purchases.selectors.purchase_selector import PurchaseSelector

        existing_payments = Payment.objects.filter(
            PurchaseSelector.get_purchase_payment_filter(
                purchase.id_purchase,
                company_id=getattr(purchase, "company_id", None),
            ),
            status=Payment.PaymentStatus.COMPLETED,
            is_active=True,
        )
        if existing_payments.exists():
            raise ValidationError(
                "No se puede cancelar una compra que tiene pagos registrados. Debe anular o revertir los pagos primero."
            )

        purchase.status = Purchase.Status.CANCELLED
        purchase.save(update_fields=["status", "updated_at"])

        DashboardMetricsService.invalidate_purchases_cache(
            company_id=getattr(purchase, "company_id", None)
        )

        try:
            from apps.notifications.services import NotificationService

            NotificationService().notify_purchase_cancelled(
                purchase_number=str(getattr(purchase, "purchase_number", purchase.pk)),
                reason="Compra cancelada.",
                company_id=getattr(purchase, "company_id", None),
                origin_id=str(purchase.pk),
            )
        except Exception:
            logger.warning(
                "Error al enviar notificación de cancelación de compra #%s.",
                purchase.pk,
                exc_info=True,
            )

        return purchase

    @staticmethod
    @transaction.atomic
    def deactivate_purchase(purchase: Purchase) -> None:
        """
        Borrado lógico de la compra.
        """
        purchase = Purchase.objects.select_for_update().get(pk=purchase.pk)
        if not purchase.is_active:
            raise ValidationError("La compra ya se encuentra desactivada.")

        PurchaseService().delete(purchase)
        DashboardMetricsService.invalidate_purchases_cache(
            company_id=getattr(purchase, "company_id", None)
        )

    @staticmethod
    @transaction.atomic
    def restore_purchase(purchase: Purchase) -> Purchase:
        """
        Restauración lógica de la compra.
        """
        purchase = Purchase.all_objects.select_for_update().get(pk=purchase.pk)
        if purchase.is_active:
            return purchase

        instance = PurchaseService().restore(purchase)
        DashboardMetricsService.invalidate_purchases_cache(
            company_id=getattr(purchase, "company_id", None)
        )
        return instance

    @staticmethod
    @transaction.atomic
    def partial_return(
        purchase_id: int,
        *,
        items: list[dict],
        reason: str,
        refund: bool = False,
        refund_method: str | None = None,
        cash_session_id: int | None = None,
        financial_account_id: int | None = None,
        user=None,
        company_id: int | None = None,
    ) -> dict:
        """
        Ejecuta una devolución parcial a proveedor sobre una compra recibida/completada:
        - Emite Nota Crédito vinculada a la Factura de Compra.
        - Descuenta stock mediante InventoryService.register_exit() (Kardex).
        - Reduce el saldo pendiente de Cuentas por Pagar o registra ingreso por reembolso.
        """
        from apps.core.exceptions.custom_exceptions import PurchaseNotFoundException
        from apps.invoices.dto.note_dto import CreditNoteCreateDTO
        from apps.invoices.models import Invoice
        from apps.invoices.services.adjustment_note_helper import (
            build_partial_return_items,
        )
        from apps.invoices.services.credit_note_service import CreditNoteService
        from apps.purchases.selectors.purchase_payable_selector import (
            PurchasePayableSelector,
        )

        qs = Purchase.objects.select_for_update().filter(
            pk=purchase_id, is_active=True
        )
        if company_id is not None:
            qs = qs.filter(company_id=company_id)
        try:
            purchase = qs.get()
        except Purchase.DoesNotExist as exc:
            raise PurchaseNotFoundException() from exc

        if purchase.status not in (
            Purchase.Status.RECEIVED,
            Purchase.Status.COMPLETED,
        ):
            raise InvalidPurchaseTransitionException(
                "Solo se permiten devoluciones de mercancía en compras ya recibidas o completadas."
            )

        origin_invoice = (
            Invoice.objects.select_for_update(of=("self",))
            .filter(
                purchase=purchase,
                document_type=Invoice.DocumentType.PURCHASE_INVOICE,
                status=Invoice.Status.ISSUED,
                is_active=True,
            )
            .order_by("id")
            .first()
        )
        if origin_invoice is None:
            raise ValidationError(
                "La compra debe contar con una Factura de Compra emitida (PURCHASE_INVOICE) para emitir la Nota Crédito de devolución."
            )

        note_items, concept = build_partial_return_items(
            origin_invoice=origin_invoice,
            requested_items=items,
        )

        result = CreditNoteService.create_and_issue(
            CreditNoteCreateDTO(
                origin_invoice_id=origin_invoice.pk,
                reason=reason,
                note_concept=concept,
                affects_inventory=True,
                refund=refund,
                refund_method=refund_method,
                cash_session_id=cash_session_id,
                financial_account_id=financial_account_id,
                items=note_items,
                company_id=purchase.company_id,
            ),
            user=user,
        )

        PurchasePayableSelector.attach_payable_metadata([purchase])
        pay_info = getattr(purchase, "_cached_payable_info", {})

        return {
            "purchase_id": purchase.id_purchase,
            "origin_invoice_id": origin_invoice.pk,
            "origin_invoice_number": origin_invoice.invoice_number,
            "credit_note": result["credit_note"],
            "inventory_movements": result["inventory_movements"],
            "refund_summary": result["refund_summary"],
            "payable_summary": {
                "original_total": str(purchase.total),
                "total_paid": str(pay_info.get("total_paid", "0.00")),
                "pending_balance": str(pay_info.get("pending_balance", "0.00")),
                "financial_status": pay_info.get("financial_status", ""),
            },
        }

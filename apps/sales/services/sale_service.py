import logging
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.core.exceptions.custom_exceptions import (
    CustomerInactiveException,
    InvalidSaleStateException,
    InvalidSaleTransitionException,
    ProductInactiveException,
    SaleHasNoDetailsException,
)
from apps.core.security.services.dashboard_metrics_service import (
    DashboardMetricsService,
)
from apps.core.services.base_service import BaseService
from apps.customers.models import Customer
from apps.inventory.models import InventoryMovement
from apps.inventory.services.inventory_service import InventoryService
from apps.invoices.models import Invoice
from apps.products.models import Product
from apps.sales.dto.sale_dto import SaleCreateDto
from apps.sales.models import Sale, SaleDetail

logger = logging.getLogger(__name__)


class SaleService(BaseService[Sale]):
    """
    Servicio encargado de la lógica de negocio de ventas.

    Centraliza la creación de la venta, sus detalles, el cálculo
    de totales y la integración transaccional con el inventario.
    """

    def __init__(self):
        super().__init__(Sale)

    @staticmethod
    @transaction.atomic
    def create_sale(
        dto: SaleCreateDto,
        user,
    ) -> Sale:
        """
        Crea una nueva venta y sus detalles.

        La venta se crea inicialmente en estado PENDING.
        El inventario no se modifica hasta completar la venta.
        customer_id == None indica Consumidor Final (venta POS sin cliente).
        """

        company_id = getattr(dto, "company_id", None)
        if not company_id:
            from apps.core.context import get_current_company_id

            company_id = get_current_company_id()

        # --- Cliente (opcional) ---
        customer = None
        if dto.customer_id is not None:
            cust_qs = Customer.objects.filter(pk=dto.customer_id)
            if company_id:
                cust_qs = cust_qs.filter(company_id=company_id)
            customer = cust_qs.first()
            if not customer:
                raise ValidationError("El cliente seleccionado no existe.")

            if not customer.is_active:
                raise CustomerInactiveException()

            if not company_id and getattr(customer, "company_id", None):
                company_id = customer.company_id

        if not user or not user.is_active:
            raise ValidationError("El usuario que registra la venta no está activo.")

        if not dto.details:
            raise SaleHasNoDetailsException()

        # Asignación de consecutivo transaccional e independiente por empresa
        from apps.core.models.company_sequence import CompanySequence
        from apps.core.services.company_sequence_service import CompanySequenceService

        if company_id:
            _, assigned_sale_number = CompanySequenceService.get_next_number(
                company_id=company_id,
                document_type=CompanySequence.DocumentType.SALE,
                prefix="VTA",
                padding=6,
            )
        else:
            assigned_sale_number = "TEMP"

        sale = Sale.objects.create(
            company_id=company_id,
            sale_number=assigned_sale_number,
            customer=customer,
            user=user,
            status=Sale.SaleStatus.PENDING,
            subtotal=Decimal("0.00"),
            discount=dto.discount,
            tax=dto.tax,
            total=Decimal("0.00"),
            payment_method=dto.payment_method,
            notes=dto.notes,
            sale_type=dto.sale_type,
            amount_received=dto.amount_received,
            change_amount=dto.change_amount,
        )

        if not company_id:
            sale.sale_number = f"VTA-{sale.id_sale:06d}"

        # Fetch all products at once to avoid N+1 queries scoped to company
        product_ids = [d.product_id for d in dto.details]
        prod_qs = Product.objects.filter(pk__in=product_ids)
        if company_id:
            prod_qs = prod_qs.filter(company_id=company_id)
        products_map = {p.id_product: p for p in prod_qs}

        subtotal_sum = Decimal("0.00")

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

            unit_price = (
                detail_dto.unit_price
                if detail_dto.unit_price is not None
                else product.sale_price
            )

            if unit_price < Decimal("0.00"):
                raise ValidationError("El precio unitario no puede ser negativo.")

            if detail_dto.quantity <= Decimal("0.00"):
                raise ValidationError("La cantidad del detalle debe ser mayor a cero.")

            if detail_dto.discount < Decimal("0.00"):
                raise ValidationError("El descuento del detalle no puede ser negativo.")

            line_total = detail_dto.quantity * unit_price

            if detail_dto.discount > line_total:
                raise ValidationError(
                    "El descuento del detalle no puede superar el subtotal de la línea."
                )

            line_subtotal = line_total - detail_dto.discount

            SaleDetail.objects.create(
                sale=sale,
                product=product,
                quantity=detail_dto.quantity,
                unit_price=unit_price,
                discount=detail_dto.discount,
                subtotal=line_subtotal,
            )

            subtotal_sum += line_subtotal

        if dto.discount > subtotal_sum:
            raise ValidationError(
                "El descuento global no puede superar el subtotal de la venta."
            )

        total = subtotal_sum - dto.discount + dto.tax

        if total < Decimal("0.00"):
            raise ValidationError("El total de la venta no puede ser negativo.")

        sale.subtotal = subtotal_sum
        sale.total = total

        # Calcular cambio si es efectivo y se especificó monto recibido
        from apps.core.enums import PaymentMethod

        if (
            PaymentMethod.is_cash(sale.payment_method)
            and sale.amount_received is not None
        ):
            if sale.amount_received >= sale.total:
                sale.change_amount = sale.amount_received - sale.total
            else:
                sale.change_amount = Decimal("0.00")

        sale.save(
            update_fields=[
                "sale_number",
                "subtotal",
                "total",
                "change_amount",
                "updated_at",
            ]
        )

        return sale

    # _get_active_product removed as it's no longer used and caused N+1 queries

    @staticmethod
    @transaction.atomic
    def update_sale(
        sale: Sale,
        dto,
    ) -> Sale:
        """
        Actualiza los campos permitidos de una venta.

        Solamente se permiten modificaciones mientras la venta
        permanezca en estado PENDING.
        """

        sale = Sale.objects.select_for_update().get(pk=sale.pk)
        if sale.status != Sale.SaleStatus.PENDING:
            raise InvalidSaleStateException(
                "Solo se pueden actualizar ventas en estado Pendiente (PENDING)."
            )

        update_fields = ["updated_at"]

        if dto.customer_id is not None:
            cust_qs = Customer.objects.filter(pk=dto.customer_id)
            if sale.company_id:
                cust_qs = cust_qs.filter(company_id=sale.company_id)
            customer = cust_qs.first()
            if not customer:
                raise ValidationError("El cliente seleccionado no existe.")

            if not customer.is_active:
                raise CustomerInactiveException()

            sale.customer = customer
            update_fields.append("customer")

        if dto.payment_method is not None:
            sale.payment_method = dto.payment_method
            update_fields.append("payment_method")

        if dto.notes is not None:
            sale.notes = dto.notes
            update_fields.append("notes")

        sale.save(update_fields=update_fields)

        return sale

    @staticmethod
    @transaction.atomic
    def complete_sale(
        sale: Sale,
        user=None,
    ) -> Sale:
        """
        Completa la venta y descuenta las existencias del inventario.

        Cada detalle genera un movimiento EXIT.
        """

        sale = Sale.objects.select_for_update().get(pk=sale.pk)
        if sale.status != Sale.SaleStatus.PENDING:
            raise InvalidSaleTransitionException(
                "Solo las ventas Pendientes pueden ser completadas."
            )

        details = sale.details.select_related("product__inventory").filter(
            is_active=True
        )

        if not details.exists():
            raise SaleHasNoDetailsException()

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
            if not hasattr(detail.product, "inventory"):
                raise ValidationError(
                    f"El producto {detail.product.code} "
                    "no tiene un registro de inventario configurado."
                )

            inventory = detail.product.inventory

            exit_data = {
                "quantity": detail.quantity,
                "reference": (f"Venta #{sale.id_sale}"),
                "notes": (f"Salida de inventario por venta #{sale.id_sale}"),
            }

            InventoryService.register_exit(
                inventory=inventory,
                data=exit_data,
                user=user,
            )

        from apps.invoices.models import Invoice

        invoice_exists = sale.invoices.filter(
            document_type=Invoice.DocumentType.SALE_INVOICE, is_active=True
        ).exists()

        if not invoice_exists:
            SaleService._create_sale_invoice(sale, details)

        SaleService._process_sale_payment(sale, user)

        sale.status = Sale.SaleStatus.COMPLETED

        sale.save(
            update_fields=[
                "status",
                "updated_at",
            ]
        )

        DashboardMetricsService.invalidate_sales_cache(
            company_id=getattr(sale, "company_id", None)
        )

        try:
            from apps.notifications.services import NotificationService

            NotificationService().notify_sale_completed(
                sale_number=str(getattr(sale, "sale_number", sale.pk)),
                total_amount=float(getattr(sale, "total", Decimal("0.00")) or 0.0),
                company_id=getattr(sale, "company_id", None),
                origin_id=str(sale.pk),
                exclude_user_id=getattr(user, "pk", None),
            )
        except Exception:
            logger.warning(
                "Error al notificar venta completada #%s.",
                sale.pk,
                exc_info=True,
            )

        return sale

    @staticmethod
    @transaction.atomic
    def quick_sale(
        dto: SaleCreateDto,
        user,
    ) -> Sale:
        """
        Crea y completa una venta en una única operación atómica (flujo POS).

        Ejecuta en una sola transacción:
          1. Validación de productos y cantidades.
          2. Validación de stock disponible.
          3. Creación de la venta y sus detalles.
          4. Cálculo de totales.
          5. Descuento del inventario.
          6. Registro del movimiento de inventario.
          7. Completado de la venta.
          8. Generación de ticket POS.
          9. Generación de factura (solo si dto.generate_invoice es True).

        Si cualquier paso falla se hace rollback completo.
        """

        # Forzamos sale_type=POS
        from dataclasses import replace as dc_replace

        dto = dc_replace(dto, sale_type=Sale.SaleType.POS)

        sale = SaleService.create_sale(dto, user)
        details = sale.details.select_related("product__inventory").filter(
            is_active=True
        )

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
            if not hasattr(detail.product, "inventory"):
                raise ValidationError(
                    f"El producto {detail.product.code} "
                    "no tiene un registro de inventario configurado."
                )

            inventory = detail.product.inventory

            # Validar stock disponible según la configuración empresarial
            from apps.configuration.services.company_parameter_service import (
                CompanyParameterService,
            )

            effective_company_id = sale.company_id or getattr(
                detail.product, "company_id", None
            )
            allow_negative = CompanyParameterService.get_typed_value(
                "ALLOW_NEGATIVE_STOCK",
                company_id=effective_company_id,
                default=False,
            )

            if not allow_negative and inventory.current_stock < detail.quantity:
                raise ValidationError(
                    f"Stock insuficiente para '{detail.product.name}'. "
                    f"Disponible: {inventory.current_stock}, "
                    f"Solicitado: {detail.quantity}."
                )

            InventoryService.register_exit(
                inventory=inventory,
                data={
                    "quantity": detail.quantity,
                    "reference": f"Venta POS #{sale.id_sale}",
                    "notes": f"Salida de inventario por venta POS #{sale.id_sale}",
                },
                user=user,
            )

        if dto.generate_invoice:
            SaleService._create_sale_invoice(sale, details)

        SaleService._process_sale_payment(sale, user)

        sale.status = Sale.SaleStatus.COMPLETED
        sale.save(update_fields=["status", "updated_at"])

        DashboardMetricsService.invalidate_sales_cache(
            company_id=getattr(sale, "company_id", None)
        )

        try:
            from apps.notifications.services import NotificationService

            NotificationService().notify_sale_completed(
                sale_number=str(getattr(sale, "sale_number", sale.pk)),
                total_amount=float(getattr(sale, "total", Decimal("0.00")) or 0.0),
                company_id=getattr(sale, "company_id", None),
                origin_id=str(sale.pk),
                exclude_user_id=getattr(user, "pk", None),
            )
        except Exception:
            logger.warning(
                "Error al notificar venta completada #%s.",
                sale.pk,
                exc_info=True,
            )

        return sale

    @staticmethod
    def _create_sale_invoice(
        sale: Sale,
        details,
        generate_invoice: bool = True,
    ) -> None:
        """
        Crea y emite la factura histórica de una venta completada.

        Si generate_invoice es False, no se genera ninguna factura
        (flujo POS ticket sin factura formal).
        """

        if not generate_invoice:
            return

        from apps.invoices.dto.invoice_dto import (
            InvoiceCreateDTO,
            InvoiceItemCreateDTO,
        )
        from apps.invoices.models import Invoice, InvoiceTemplate
        from apps.invoices.services.invoice_service import InvoiceService

        base_tmpl_qs = InvoiceTemplate.objects.filter(
            document_type=InvoiceTemplate.DocumentType.SALE_INVOICE,
            is_active=True,
        ).order_by("-is_default")
        template = None
        if sale.company_id is not None:
            template = base_tmpl_qs.filter(company_id=sale.company_id).first()
        if template is None:
            template = base_tmpl_qs.filter(company__isnull=True).first()

        if template is None:
            raise ValidationError(
                "No existe una plantilla de factura de venta activa. "
                "Por favor configure una plantilla en el módulo de facturación antes de procesar ventas."
            )

        items = [
            InvoiceItemCreateDTO(
                product_id=detail.product_id,
                quantity=detail.quantity,
                unit_price=detail.unit_price,
                discount=detail.discount,
            )
            for detail in details
        ]

        invoice = InvoiceService.create_invoice(
            InvoiceCreateDTO(
                document_type=Invoice.DocumentType.SALE_INVOICE,
                template_id=template.id,
                invoice_number=f"FAC-VTA-{sale.id_sale:06d}",
                issue_date=timezone.now().date(),
                sale_id=sale.id_sale,
                discount=sale.discount,
                tax=sale.tax,
                notes=f"Factura generada automáticamente por venta #{sale.id_sale}",
                items=items,
            )
        )

        InvoiceService.issue_invoice(invoice)

    @staticmethod
    @transaction.atomic
    def cancel_sale(
        sale: Sale,
        user=None,
        reason: str = "",
    ) -> Sale:
        """
        Cancela una venta.

        Si la venta ya estaba completada, se revierten las
        salidas de inventario mediante movimientos ENTRY.
        """

        sale = (
            Sale.objects.select_for_update()
            .prefetch_related("details__product__inventory", "payments")
            .get(pk=sale.pk)
        )

        if sale.status == Sale.SaleStatus.CANCELLED:
            raise InvalidSaleTransitionException("La venta ya se encuentra cancelada.")

        if sale.status == Sale.SaleStatus.PENDING:
            sale.status = Sale.SaleStatus.CANCELLED

            sale.save(
                update_fields=[
                    "status",
                    "updated_at",
                ]
            )

            return sale

        if sale.status != Sale.SaleStatus.COMPLETED:
            raise InvalidSaleTransitionException(
                "La venta no puede ser cancelada desde el estado actual."
            )

        details = sale.details.select_related("product__inventory").filter(
            is_active=True
        )

        if not details.exists():
            raise SaleHasNoDetailsException()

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
            if not hasattr(detail.product, "inventory"):
                raise ValidationError(
                    f"El producto {detail.product.code} "
                    "no tiene un registro de inventario configurado."
                )

            inventory = detail.product.inventory

            reversal_reference = f"Cancelación venta #{sale.id_sale}"
            reversal_exists = InventoryMovement.objects.filter(
                inventory=inventory,
                movement_type=InventoryMovement.MovementType.ENTRY,
                reference=reversal_reference,
            ).exists()

            if not reversal_exists:
                entry_data = {
                    "quantity": detail.quantity,
                    "reference": reversal_reference,
                    "notes": (
                        "Reversión de salida de inventario "
                        f"por cancelación de venta #{sale.id_sale}"
                    ),
                }

                InventoryService.register_entry(
                    inventory=inventory,
                    data=entry_data,
                    user=user,
                )

        sale_invoices = Invoice.objects.select_for_update().filter(
            sale=sale,
            document_type=Invoice.DocumentType.SALE_INVOICE,
        )

        for invoice in sale_invoices:
            from apps.invoices.services.invoice_service import InvoiceService

            InvoiceService.cancel_invoice(invoice)

        SaleService._reverse_sale_payment(sale, user)

        sale.status = Sale.SaleStatus.CANCELLED

        sale.save(
            update_fields=[
                "status",
                "updated_at",
            ]
        )

        DashboardMetricsService.invalidate_sales_cache(
            company_id=getattr(sale, "company_id", None)
        )

        try:
            from apps.notifications.services import NotificationService

            NotificationService().notify_sale_cancelled(
                sale_number=str(getattr(sale, "sale_number", sale.pk)),
                reason=reason,
                company_id=getattr(sale, "company_id", None),
                origin_id=str(sale.pk),
                exclude_user_id=getattr(user, "pk", None),
            )
        except Exception:
            pass

        return sale

    @staticmethod
    @transaction.atomic
    def deactivate_sale(
        sale: Sale,
    ) -> None:
        """
        Desactiva lógicamente una venta.
        """

        sale = Sale.objects.select_for_update().get(pk=sale.pk)
        if not sale.is_active:
            raise ValidationError("La venta ya se encuentra desactivada.")

        SaleService().delete(sale)

    @staticmethod
    @transaction.atomic
    def restore_sale(
        sale: Sale,
    ) -> Sale:
        """
        Restaura lógicamente una venta.
        """

        sale = Sale.all_objects.select_for_update().get(pk=sale.pk)
        if sale.is_active:
            return sale

        return SaleService().restore(sale)

    @staticmethod
    def _process_sale_payment(sale: Sale, user):
        """
        Registra el pago de la venta y el movimiento de caja correspondiente.
        """
        from apps.cash.dto.cash_movement_dto import CashMovementCreateDto
        from apps.cash.dto.payment_dto import PaymentCreateDto
        from apps.cash.models.cash_movement import CashMovement
        from apps.cash.models.cash_session import CashSession
        from apps.cash.models.payment import Payment
        from apps.cash.services.cash_movement_service import CashMovementService
        from apps.cash.services.payment_service import PaymentService
        from apps.core.enums import PaymentMethod, PaymentStatus

        session_qs = CashSession.objects.filter(
            user=user, status=CashSession.SessionStatus.OPEN, is_active=True
        )
        if sale.company_id:
            session_qs = session_qs.filter(company_id=sale.company_id)
        session = session_qs.first()

        if sale.sale_type == sale.SaleType.POS and not session:
            raise ValidationError(
                "Para realizar ventas POS debe tener una sesión de caja abierta."
            )

        # Venta a crédito: genera registro de pago PENDING para cartera y NO afecta la caja
        if sale.payment_method == PaymentMethod.CREDIT:
            Payment.objects.create(
                sale=sale,
                amount=sale.total,
                payment_method=PaymentMethod.CREDIT,
                status=PaymentStatus.PENDING,
                reference=f"Crédito venta #{sale.sale_number}",
                notes="Venta a crédito pendiente de cobro",
            )
            return

        # Para contado (CASH, CARD, TRANSFER, OTHER), generar el pago completado
        payment_dto = PaymentCreateDto(
            sale_id=sale.pk,
            amount=sale.total,
            payment_method=sale.payment_method,
            status=PaymentStatus.COMPLETED,
            reference=f"Venta #{sale.sale_number}",
        )
        payment = PaymentService.create_payment(payment_dto)

        # Solo si hay sesión abierta se genera impacto en caja
        if session:
            is_cash = PaymentMethod.is_cash(payment.payment_method)
            movement_dto = CashMovementCreateDto(
                cash_session_id=session.pk,
                payment_id=payment.pk,
                amount=payment.amount,
                movement_type=CashMovement.MovementType.IN,
                is_cash=is_cash,
                reference=f"Cobro venta #{sale.sale_number}",
                description=f"Pago por venta {sale.sale_number}",
            )
            CashMovementService.create_movement(movement_dto)

        # --- Integración con módulo financiero ---
        try:
            from apps.core.enums import PaymentMethod
            from apps.finance.dto import FinancialMovementCreateDTO
            from apps.finance.models import FinancialAccount, FinancialMovement
            from apps.finance.services import FinancialMovementService

            # Buscamos la cuenta contable segun el metodo de pago y empresa
            account_type = (
                FinancialAccount.AccountType.CASH
                if PaymentMethod.is_cash(sale.payment_method)
                else FinancialAccount.AccountType.BANK
            )
            if sale.company_id:
                account = (
                    FinancialAccount.objects.filter(
                        company_id=sale.company_id,
                        account_type=account_type,
                        is_active=True,
                    ).first()
                )
            else:
                account = None

            if account:
                movement_dto = FinancialMovementCreateDTO(
                    account_id=account.id_financial_account,
                    movement_type=FinancialMovement.MovementType.INFLOW,
                    amount=sale.total,
                    movement_date=sale.sale_date or timezone.now().date(),
                    description=f"Ingreso por venta {sale.sale_number}",
                    origin_type=FinancialMovement.OriginType.SALE,
                    origin_id=sale.id_sale,
                    payment_method=sale.payment_method,
                )
                FinancialMovementService.record_movement(movement_dto, user=user)

        except Exception as e:
            import logging

            logging.getLogger(__name__).error(
                f"Error al registrar movimiento financiero para la venta {sale.sale_number}: {str(e)}"
            )

    @staticmethod
    def _reverse_sale_payment(sale: Sale, user):
        """
        Revierte los pagos de una venta cancelada y genera la salida de caja.
        """
        from apps.cash.dto.cash_movement_dto import CashMovementCreateDto
        from apps.cash.models.cash_movement import CashMovement
        from apps.cash.models.cash_session import CashSession
        from apps.cash.services.cash_movement_service import CashMovementService
        from apps.core.enums import PaymentMethod, PaymentStatus

        session_qs = CashSession.objects.filter(
            user=user, status=CashSession.SessionStatus.OPEN, is_active=True
        )
        if sale.company_id:
            session_qs = session_qs.filter(company_id=sale.company_id)
        session = session_qs.first()

        payments = sale.payments.exclude(status=PaymentStatus.CANCELLED)
        for payment in payments:
            was_completed = payment.status == PaymentStatus.COMPLETED
            payment.status = PaymentStatus.CANCELLED
            payment.save(update_fields=["status", "updated_at"])

            if was_completed and session:
                is_cash = PaymentMethod.is_cash(payment.payment_method)
                movement_dto = CashMovementCreateDto(
                    cash_session_id=session.pk,
                    payment_id=payment.pk,
                    amount=payment.amount,
                    movement_type=CashMovement.MovementType.OUT,
                    is_cash=is_cash,
                    reference=f"Reverso venta #{sale.sale_number}",
                    description=f"Reverso de pago por cancelación de venta {sale.sale_number}",
                )
                CashMovementService.create_movement(movement_dto)

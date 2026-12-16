import logging
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.core.exceptions.custom_exceptions import (
    CustomerInactiveException,
    CustomerRequiredForFormalInvoiceException,
    InvalidSaleStateException,
    InvalidSaleTransitionException,
    ProductInactiveException,
    SaleHasNoDetailsException,
)
from apps.core.security.services.dashboard_metrics_service import (
    DashboardMetricsService,
)
from apps.core.services.base_service import BaseService
from apps.core.utils.transactions import run_post_commit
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

        # --- Validaciones de políticas comerciales desde Centro de Configuración ---
        from apps.configuration.services.company_parameter_service import (
            CompanyParameterService,
        )
        from apps.configuration.services.monetary_service import MonetaryService
        from apps.core.enums import PaymentMethod

        sales_cfg = CompanyParameterService.get_company_settings_bundle(
            company_id,
            (
                "REQUIRE_CUSTOMER_ON_SALE",
                "ALLOW_CUSTOMER_CREDIT",
                "PAYMENT_METHODS",
                "MAX_DISCOUNT_PERCENTAGE",
                "DECIMAL_PLACES",
                "ROUNDING_MODE",
                "TAX_ENABLED",
                "DEFAULT_TAX_RATE",
            ),
        )

        if sales_cfg.get("REQUIRE_CUSTOMER_ON_SALE", False) and dto.customer_id is None:
            raise ValidationError(
                "La configuración de la empresa exige seleccionar un cliente para registrar la venta."
            )

        if dto.payment_method == PaymentMethod.CREDIT and dto.customer_id is None:
            raise ValidationError(
                "Las ventas a crédito requieren seleccionar un cliente válido para generar cartera."
            )

        if (
            not sales_cfg.get("ALLOW_CUSTOMER_CREDIT", True)
            and dto.payment_method == PaymentMethod.CREDIT
        ):
            raise ValidationError(
                "Las ventas a crédito se encuentran deshabilitadas en la configuración de la empresa."
            )

        raw_allowed_methods = str(sales_cfg.get("PAYMENT_METHODS") or "").strip()
        if raw_allowed_methods:
            allowed_tokens = {
                tok.strip().upper()
                for tok in raw_allowed_methods.split(",")
                if tok.strip()
            }
            method_aliases = {
                PaymentMethod.CASH: {"CASH", "EFECTIVO"},
                PaymentMethod.CARD: {"CARD", "TARJETA"},
                PaymentMethod.TRANSFER: {"TRANSFER", "TRANSFERENCIA"},
                PaymentMethod.CREDIT: {"CREDIT", "CREDITO"},
                PaymentMethod.OTHER: {"OTHER", "OTRO"},
            }
            if dto.payment_method not in allowed_tokens and not (
                method_aliases.get(dto.payment_method, set()) & allowed_tokens
            ):
                raise ValidationError(
                    f"El método de pago '{dto.payment_method}' no está habilitado en la configuración de la empresa."
                )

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
        gross_sum = Decimal("0.00")
        line_discounts_sum = Decimal("0.00")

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

            line_subtotal = MonetaryService.round_amount(
                line_total - detail_dto.discount,
                company_id=company_id,
                decimal_places=sales_cfg.get("DECIMAL_PLACES"),
                rounding_mode=sales_cfg.get("ROUNDING_MODE"),
            )

            SaleDetail.objects.create(
                sale=sale,
                product=product,
                quantity=detail_dto.quantity,
                unit_price=unit_price,
                discount=detail_dto.discount,
                subtotal=line_subtotal,
            )

            gross_sum += line_total
            line_discounts_sum += detail_dto.discount
            subtotal_sum += line_subtotal

        if dto.discount > subtotal_sum:
            raise ValidationError(
                "El descuento global no puede superar el subtotal de la venta."
            )

        total_discount = line_discounts_sum + dto.discount
        if gross_sum > Decimal("0.00") and total_discount > Decimal("0.00"):
            max_discount_pct = Decimal(
                str(sales_cfg.get("MAX_DISCOUNT_PERCENTAGE", "100") or "100")
            )
            effective_discount_pct = (total_discount / gross_sum) * Decimal("100")
            if effective_discount_pct > max_discount_pct:
                raise ValidationError(
                    f"El descuento aplicado ({effective_discount_pct:.2f}%) supera el máximo autorizado ({max_discount_pct}%)."
                )

        subtotal_rounded = MonetaryService.round_amount(
            subtotal_sum,
            company_id=company_id,
            decimal_places=sales_cfg.get("DECIMAL_PLACES"),
            rounding_mode=sales_cfg.get("ROUNDING_MODE"),
        )
        discount_rounded = MonetaryService.round_amount(
            dto.discount,
            company_id=company_id,
            decimal_places=sales_cfg.get("DECIMAL_PLACES"),
            rounding_mode=sales_cfg.get("ROUNDING_MODE"),
        )
        taxable_base = subtotal_rounded - discount_rounded
        if getattr(dto, "apply_configured_tax", False):
            effective_tax = MonetaryService.calculate_tax(
                taxable_base, company_id=company_id
            )
        else:
            effective_tax = MonetaryService.round_amount(
                dto.tax,
                company_id=company_id,
                decimal_places=sales_cfg.get("DECIMAL_PLACES"),
                rounding_mode=sales_cfg.get("ROUNDING_MODE"),
            )

        total = MonetaryService.round_amount(
            subtotal_rounded - discount_rounded + effective_tax,
            company_id=company_id,
            decimal_places=sales_cfg.get("DECIMAL_PLACES"),
            rounding_mode=sales_cfg.get("ROUNDING_MODE"),
        )

        if total < Decimal("0.00"):
            raise ValidationError("El total de la venta no puede ser negativo.")

        sale.subtotal = subtotal_rounded
        sale.discount = discount_rounded
        sale.tax = effective_tax
        sale.total = total

        # Calcular cambio si es efectivo y se especificó monto recibido
        if (
            PaymentMethod.is_cash(sale.payment_method)
            and sale.amount_received is not None
        ):
            if sale.amount_received >= sale.total:
                sale.change_amount = MonetaryService.round_amount(
                    sale.amount_received - sale.total,
                    company_id=company_id,
                    decimal_places=sales_cfg.get("DECIMAL_PLACES"),
                    rounding_mode=sales_cfg.get("ROUNDING_MODE"),
                )
            else:
                sale.change_amount = Decimal("0.00")

        sale.save(
            update_fields=[
                "sale_number",
                "subtotal",
                "discount",
                "tax",
                "total",
                "change_amount",
                "updated_at",
            ]
        )

        sale._pending_due_date = getattr(dto, "due_date", None)
        sale._cash_session_id = getattr(dto, "cash_session_id", None)
        sale._financial_account_id = getattr(dto, "financial_account_id", None)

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

        pending_due_date = getattr(sale, "_pending_due_date", None)
        cash_session_id = getattr(sale, "_cash_session_id", None)
        financial_account_id = getattr(sale, "_financial_account_id", None)

        sale = Sale.objects.select_for_update().get(pk=sale.pk)
        if pending_due_date is not None:
            sale._pending_due_date = pending_due_date
        if cash_session_id is not None:
            sale._cash_session_id = cash_session_id
        if financial_account_id is not None:
            sale._financial_account_id = financial_account_id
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
            SaleService._create_sale_document(
                sale,
                details,
                document_type=Invoice.DocumentType.SALE_INVOICE,
                required=True,
            )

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

        def _notify():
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

        run_post_commit(_notify)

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
          8. Generación del documento (POS_TICKET o SALE_INVOICE).
          9. Registro de pago y completado de la venta.

        Si cualquier paso falla se hace rollback completo.
        """

        # Forzamos sale_type=POS
        from dataclasses import replace as dc_replace

        dto = dc_replace(dto, sale_type=Sale.SaleType.POS)

        if dto.generate_invoice and dto.customer_id is None:
            raise CustomerRequiredForFormalInvoiceException()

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

        from apps.configuration.services.company_parameter_service import (
            CompanyParameterService,
        )

        stock_cfg = CompanyParameterService.get_company_settings_bundle(
            sale.company_id,
            ("ALLOW_NEGATIVE_STOCK", "STOCK_VALIDATION_ENABLED"),
        )
        allow_negative = bool(stock_cfg.get("ALLOW_NEGATIVE_STOCK", False))
        stock_validation_enabled = bool(stock_cfg.get("STOCK_VALIDATION_ENABLED", True))

        for detail in details:
            if not hasattr(detail.product, "inventory"):
                raise ValidationError(
                    f"El producto {detail.product.code} "
                    "no tiene un registro de inventario configurado."
                )

            inventory = detail.product.inventory

            if (
                stock_validation_enabled
                and not allow_negative
                and inventory.current_stock < detail.quantity
            ):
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

        document_type = (
            Invoice.DocumentType.SALE_INVOICE
            if dto.generate_invoice
            else Invoice.DocumentType.POS_TICKET
        )
        SaleService._create_sale_document(
            sale,
            details,
            document_type=document_type,
            required=dto.generate_invoice,
        )

        SaleService._process_sale_payment(sale, user)

        sale.status = Sale.SaleStatus.COMPLETED
        sale.save(update_fields=["status", "updated_at"])

        DashboardMetricsService.invalidate_sales_cache(
            company_id=getattr(sale, "company_id", None)
        )

        def _notify_quick():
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
                    "Error al notificar venta POS completada #%s.",
                    sale.pk,
                    exc_info=True,
                )

        run_post_commit(_notify_quick)

        return sale

    @staticmethod
    def _create_sale_invoice(
        sale: Sale,
        details,
        generate_invoice: bool = True,
    ) -> None:
        """Compatibilidad: genera factura formal de venta si generate_invoice es True."""
        if not generate_invoice:
            return
        SaleService._create_sale_document(
            sale,
            details,
            document_type=Invoice.DocumentType.SALE_INVOICE,
            required=True,
        )

    @staticmethod
    def _create_sale_document(
        sale: Sale,
        details,
        document_type: str,
        required: bool = True,
    ) -> None:
        """
        Crea y emite el documento comercial de una venta.

        SaleService no selecciona HTML: resuelve tipo documental y delega
        plantilla y persistencia a InvoiceTemplateSelector e InvoiceService.
        """
        from apps.configuration.services.company_parameter_service import (
            CompanyParameterService,
        )
        from apps.invoices.dto.invoice_dto import (
            InvoiceCreateDTO,
            InvoiceItemCreateDTO,
        )
        from apps.invoices.models import Invoice
        from apps.invoices.selectors.invoice_template_selector import (
            InvoiceTemplateSelector,
        )
        from apps.invoices.services.invoice_service import InvoiceService

        allowed_types = {
            Invoice.DocumentType.SALE_INVOICE,
            Invoice.DocumentType.POS_TICKET,
        }
        if document_type not in allowed_types:
            raise ValidationError(
                "El tipo de documento solicitado no es válido para una venta."
            )

        template = InvoiceTemplateSelector.resolve_active_template(
            document_type,
            company_id=sale.company_id,
        )
        if template is None:
            if not required:
                logger.warning(
                    "Venta #%s sin plantilla activa para %s; se omite el documento.",
                    sale.pk,
                    document_type,
                )
                return
            type_label = (
                "factura de venta"
                if document_type == Invoice.DocumentType.SALE_INVOICE
                else "ticket POS"
            )
            raise ValidationError(
                f"No existe una plantilla de {type_label} activa para la empresa. "
                "Configure una plantilla en el módulo de Configuración."
            )

        if template.document_type != document_type:
            raise ValidationError(
                "La plantilla resuelta no corresponde al tipo de documento solicitado."
            )

        invoice_prefix = (
            str(
                CompanyParameterService.get_typed_value(
                    "INVOICE_PREFIX",
                    company_id=sale.company_id,
                    default="FAC",
                )
                or "FAC"
            )
            .strip()
            .upper()
            .rstrip("-")[:10]
            or "FAC"
        )
        from apps.core.models.company_sequence import CompanySequence
        from apps.core.services.company_sequence_service import CompanySequenceService

        if sale.company_id:
            if document_type == Invoice.DocumentType.POS_TICKET:
                _, invoice_number = CompanySequenceService.get_next_number(
                    company_id=sale.company_id,
                    document_type=CompanySequence.DocumentType.POS_TICKET,
                    prefix="TCK",
                    padding=6,
                )
            else:
                _, invoice_number = CompanySequenceService.get_next_number(
                    company_id=sale.company_id,
                    document_type=CompanySequence.DocumentType.INVOICE,
                    prefix=invoice_prefix,
                    padding=6,
                )
        else:
            invoice_number = (
                f"TCK-{sale.sale_number}"
                if document_type == Invoice.DocumentType.POS_TICKET
                else f"{invoice_prefix}-{sale.id_sale:06d}"
            )

        notes = (
            f"Ticket POS generado automáticamente por venta {sale.sale_number}"
            if document_type == Invoice.DocumentType.POS_TICKET
            else f"Factura generada automáticamente por venta {sale.sale_number}"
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

        due_date = getattr(sale, "_pending_due_date", None)
        invoice = InvoiceService.create_invoice(
            InvoiceCreateDTO(
                document_type=document_type,
                template_id=template.id,
                invoice_number=invoice_number,
                issue_date=timezone.localdate(),
                due_date=due_date,
                sale_id=sale.id_sale,
                discount=sale.discount,
                tax=sale.tax,
                notes=notes,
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
        *,
        cash_session_id: int | None = None,
    ) -> Sale:
        """
        Anula una venta exigiendo motivo obligatorio (>= 5 caracteres).
        Coordina atómicamente: devolución de inventario, anulación de todos los
        documentos asociados (SALE_INVOICE y POS_TICKET), cancelación de pagos,
        reverso financiero en Tesorería, egreso en caja abierta (sin alterar
        turnos cerrados) y trazabilidad en AuditLog e historial.
        """
        clean_reason = (reason or "").strip()
        if len(clean_reason) < 5:
            raise ValidationError(
                "Debe indicar un motivo de anulación obligatorio de al menos 5 caracteres."
            )

        sale = (
            Sale.objects.select_for_update()
            .prefetch_related("details__product__inventory", "payments")
            .get(pk=sale.pk)
        )

        if sale.status == Sale.SaleStatus.CANCELLED:
            raise InvalidSaleTransitionException("La venta ya se encuentra cancelada.")

        previous_status = sale.status
        stamp = timezone.localtime(timezone.now()).strftime("%Y-%m-%d %H:%M")
        username = getattr(user, "username", None) or "sistema"
        cancel_note = f"[ANULACIÓN {stamp} por {username}]: {clean_reason}"

        if sale.status == Sale.SaleStatus.PENDING:
            sale.status = Sale.SaleStatus.CANCELLED
            sale.notes = (
                f"{sale.notes}\n{cancel_note}".strip() if sale.notes else cancel_note
            )
            sale._change_reason = clean_reason[:100]
            sale.save(update_fields=["status", "notes", "updated_at"])

            SaleService._record_cancellation_audit(
                sale=sale,
                user=user,
                previous_status=previous_status,
                reason=clean_reason,
                refund_summary={"mode": "NO_FINANCIAL_IMPACT"},
            )
            DashboardMetricsService.invalidate_sales_cache(
                company_id=getattr(sale, "company_id", None)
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
                        f"por cancelación de venta #{sale.id_sale} ({clean_reason})"
                    ),
                }

                InventoryService.register_entry(
                    inventory=inventory,
                    data=entry_data,
                    user=user,
                )

        # Anular TODOS los documentos asociados (SALE_INVOICE y POS_TICKET)
        sale_invoices = (
            Invoice.objects.select_for_update()
            .filter(
                sale=sale,
                document_type__in=[
                    Invoice.DocumentType.SALE_INVOICE,
                    Invoice.DocumentType.POS_TICKET,
                ],
                is_active=True,
            )
            .exclude(status=Invoice.Status.CANCELLED)
        )

        for invoice in sale_invoices:
            from apps.invoices.services.invoice_service import InvoiceService

            if invoice.status == Invoice.Status.ISSUED:
                InvoiceService.cancel_invoice(
                    invoice,
                    reason=clean_reason,
                    allow_sale_linked=True,
                )
            elif invoice.status == Invoice.Status.DRAFT:
                invoice.status = Invoice.Status.CANCELLED
                invoice.notes = (
                    f"{invoice.notes}\n{cancel_note}".strip()
                    if invoice.notes
                    else cancel_note
                )
                invoice._change_reason = clean_reason[:100]
                invoice.save(update_fields=["status", "notes", "updated_at"])

        refund_summary = SaleService._reverse_sale_payment(
            sale,
            user,
            reason=clean_reason,
            cash_session_id=cash_session_id,
        )

        sale.status = Sale.SaleStatus.CANCELLED
        sale.notes = (
            f"{sale.notes}\n{cancel_note}".strip() if sale.notes else cancel_note
        )
        sale._change_reason = clean_reason[:100]
        sale.save(
            update_fields=[
                "status",
                "notes",
                "updated_at",
            ]
        )

        SaleService._record_cancellation_audit(
            sale=sale,
            user=user,
            previous_status=previous_status,
            reason=clean_reason,
            refund_summary=refund_summary,
        )

        DashboardMetricsService.invalidate_sales_cache(
            company_id=getattr(sale, "company_id", None)
        )

        def _notify_cancel():
            try:
                from apps.notifications.services import NotificationService

                NotificationService().notify_sale_cancelled(
                    sale_number=str(getattr(sale, "sale_number", sale.pk)),
                    reason=clean_reason,
                    company_id=getattr(sale, "company_id", None),
                    origin_id=str(sale.pk),
                    exclude_user_id=getattr(user, "pk", None),
                )
            except Exception:
                logger.warning(
                    "Error al notificar anulación de venta #%s.",
                    sale.pk,
                    exc_info=True,
                )

        run_post_commit(_notify_cancel)

        return sale

    @staticmethod
    def _record_cancellation_audit(
        *,
        sale: Sale,
        user,
        previous_status: str,
        reason: str,
        refund_summary: dict,
    ) -> None:
        from apps.core.models.audit_log import AuditLog

        try:
            AuditLog.objects.create(
                user=user if getattr(user, "is_authenticated", False) else None,
                company_id=getattr(sale, "company_id", None),
                method="POST",
                path=f"/api/v1/sales/{sale.pk}/cancel/",
                status_code=200,
                payload={
                    "event": "SALE_CANCELLED",
                    "sale_id": sale.pk,
                    "sale_number": sale.sale_number,
                    "previous_status": previous_status,
                    "reason": reason,
                    "cancelled_at": timezone.now().isoformat(),
                    "refund_summary": refund_summary,
                },
            )
        except Exception:
            logger.warning(
                "No se pudo registrar AuditLog para anulación de venta #%s.",
                sale.pk,
                exc_info=True,
            )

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

        explicit_session_id = getattr(sale, "_cash_session_id", None)
        session = None
        if explicit_session_id:
            session = CashSession.objects.filter(
                pk=explicit_session_id,
                company_id=sale.company_id,
                status=CashSession.SessionStatus.OPEN,
                is_active=True,
            ).first()
        if session is None:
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

        # Venta a crédito: genera registro de pago PENDING para cartera y NO afecta la caja ni Tesorería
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

        # --- Integración con módulo financiero (Tesorería) ---
        try:
            from apps.finance.dto import FinancialMovementCreateDTO
            from apps.finance.models import FinancialAccount, FinancialMovement
            from apps.finance.services import FinancialMovementService

            explicit_account_id = getattr(sale, "_financial_account_id", None)
            account = None
            if explicit_account_id and sale.company_id:
                account = FinancialAccount.objects.filter(
                    pk=explicit_account_id,
                    company_id=sale.company_id,
                    is_active=True,
                ).first()
            elif sale.company_id:
                account_type = (
                    FinancialAccount.AccountType.CASH
                    if PaymentMethod.is_cash(sale.payment_method)
                    else FinancialAccount.AccountType.BANK
                )
                account = (
                    FinancialAccount.objects.filter(
                        company_id=sale.company_id,
                        account_type=account_type,
                        is_active=True,
                    )
                    .order_by("id_financial_account")
                    .first()
                )

            if account:
                movement_dto = FinancialMovementCreateDTO(
                    account_id=account.id_financial_account,
                    movement_type=FinancialMovement.MovementType.INFLOW,
                    amount=sale.total,
                    movement_date=timezone.localdate(),
                    description=f"Ingreso por venta {sale.sale_number}",
                    reference=f"PAY-{payment.id_payment}",
                    origin_type=FinancialMovement.OriginType.SALE,
                    origin_id=sale.id_sale,
                    payment_method=sale.payment_method,
                )
                FinancialMovementService.record_movement(movement_dto, user=user)

        except Exception:
            logger.exception(
                "Error al registrar el movimiento financiero de la venta %s.",
                sale.sale_number,
            )
            raise

    @staticmethod
    def _reverse_sale_payment(
        sale: Sale,
        user,
        *,
        reason: str = "",
        cash_session_id: int | None = None,
    ) -> dict:
        """
        Revierte los pagos de una venta anulada:
        - Nunca modifica una sesión de caja ya cerrada.
        - Si hay sesión de caja abierta (propia o autorizada) y el cobro fue en caja,
          genera CashMovement(OUT) idempotente.
        - Reversa todos los FinancialMovement asociados en Tesorería vía contra-movimiento.
        """
        from apps.cash.dto.cash_movement_dto import CashMovementCreateDto
        from apps.cash.models.cash_movement import CashMovement
        from apps.cash.models.cash_session import CashSession
        from apps.cash.services.cash_movement_service import CashMovementService
        from apps.core.enums import PaymentMethod, PaymentStatus
        from apps.finance.models import FinancialMovement
        from apps.finance.services import FinancialMovementService

        open_session = None
        if cash_session_id:
            candidate = CashSession.objects.filter(
                pk=cash_session_id,
                company_id=sale.company_id,
                is_active=True,
            ).first()
            if not candidate:
                raise ValidationError("La sesión de caja especificada no existe.")
            if candidate.status != CashSession.SessionStatus.OPEN:
                raise ValidationError(
                    "No se permite afectar una sesión de caja ya cerrada."
                )
            open_session = candidate
        else:
            session_qs = CashSession.objects.filter(
                user=user, status=CashSession.SessionStatus.OPEN, is_active=True
            )
            if sale.company_id:
                session_qs = session_qs.filter(company_id=sale.company_id)
            open_session = session_qs.first()

        payments = list(
            sale.payments.select_for_update()
            .exclude(status__in=[PaymentStatus.CANCELLED, PaymentStatus.REFUNDED])
            .filter(is_active=True)
        )
        cash_reversals_count = 0
        treasury_reversals_count = 0
        closed_session_skipped = False

        for payment in payments:
            was_completed = payment.status == PaymentStatus.COMPLETED
            payment.status = PaymentStatus.CANCELLED
            if reason:
                stamp = timezone.localtime(timezone.now()).strftime("%Y-%m-%d %H:%M")
                username = getattr(user, "username", None) or "sistema"
                note_line = f"[ANULACIÓN {stamp} por {username}]: {reason}"
                payment.notes = (
                    f"{payment.notes}\n{note_line}".strip()
                    if payment.notes
                    else note_line
                )
                payment._change_reason = reason[:100]
                payment.save(update_fields=["status", "notes", "updated_at"])
            else:
                payment.save(update_fields=["status", "updated_at"])

            if was_completed:
                orig_cash = (
                    CashMovement.objects.select_related("cash_session")
                    .filter(
                        payment=payment,
                        movement_type=CashMovement.MovementType.IN,
                        is_active=True,
                    )
                    .first()
                )
                if (
                    orig_cash is not None
                    and orig_cash.cash_session.status
                    == CashSession.SessionStatus.CLOSED
                ):
                    closed_session_skipped = True

                target_session = None
                if (
                    orig_cash is not None
                    and orig_cash.cash_session.status == CashSession.SessionStatus.OPEN
                    and (
                        cash_session_id is None
                        or orig_cash.cash_session_id == cash_session_id
                    )
                ):
                    target_session = orig_cash.cash_session
                elif open_session is not None and (
                    orig_cash is not None
                    or PaymentMethod.is_cash(payment.payment_method)
                ):
                    target_session = open_session

                if (
                    target_session is not None
                    and not CashMovement.objects.filter(
                        payment=payment,
                        movement_type=CashMovement.MovementType.OUT,
                        is_active=True,
                    ).exists()
                ):
                    is_cash = PaymentMethod.is_cash(payment.payment_method)
                    movement_dto = CashMovementCreateDto(
                        cash_session_id=target_session.pk,
                        payment_id=payment.pk,
                        amount=payment.amount,
                        movement_type=CashMovement.MovementType.OUT,
                        is_cash=is_cash,
                        reference=f"Reverso venta #{sale.sale_number}",
                        description=(
                            f"Reverso de pago por cancelación de venta {sale.sale_number}"
                            + (f": {reason}" if reason else "")
                        ),
                    )
                    CashMovementService.create_movement(movement_dto)
                    cash_reversals_count += 1

        sale_fin_movements = list(
            FinancialMovement.objects.select_for_update()
            .filter(
                origin_type=FinancialMovement.OriginType.SALE,
                origin_id=sale.id_sale,
                status=FinancialMovement.MovementStatus.COMPLETED,
                is_active=True,
            )
            .order_by("id_financial_movement")
        )
        for fin_mov in sale_fin_movements:
            FinancialMovementService.reverse_movement(
                movement_id=fin_mov.pk,
                reason=f"Anulación venta {sale.sale_number}: {reason or 'Anulación comercial'}",
                user=user,
                company_id=sale.company_id,
                allow_commercial_origin=True,
            )
            treasury_reversals_count += 1

        return {
            "cancelled_payments": len(payments),
            "cash_reversals_count": cash_reversals_count,
            "treasury_reversals_count": treasury_reversals_count,
            "closed_session_preserved": closed_session_skipped,
        }

    @staticmethod
    @transaction.atomic
    def partial_return(
        sale_id: int,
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
        Ejecuta una devolución parcial de productos sobre una venta completada:
        - Bloquea la venta y su documento origen bajo SELECT FOR UPDATE.
        - Valida que las cantidades devueltas no superen las disponibles.
        - Emite automáticamente la Nota Crédito correspondiente.
        - Reingresa unidades al inventario (registrando Kardex).
        - Ajusta cartera o ejecuta reembolso en caja/tesorería si aplica.
        """
        from apps.core.exceptions.custom_exceptions import SaleNotFoundException
        from apps.invoices.dto.note_dto import CreditNoteCreateDTO
        from apps.invoices.models import Invoice
        from apps.invoices.services.adjustment_note_helper import (
            build_partial_return_items,
        )
        from apps.invoices.services.credit_note_service import CreditNoteService
        from apps.sales.selectors.sale_selector import SaleSelector

        qs = Sale.objects.select_for_update().filter(pk=sale_id, is_active=True)
        if company_id is not None:
            qs = qs.filter(company_id=company_id)
        try:
            sale = qs.get()
        except Sale.DoesNotExist as exc:
            raise SaleNotFoundException() from exc

        if sale.status != Sale.SaleStatus.COMPLETED:
            raise InvalidSaleTransitionException(
                "Solo se permiten devoluciones parciales sobre ventas completadas."
            )

        origin_invoice = (
            Invoice.objects.select_for_update(of=("self",))
            .filter(
                sale=sale,
                document_type__in=[
                    Invoice.DocumentType.SALE_INVOICE,
                    Invoice.DocumentType.POS_TICKET,
                ],
                status=Invoice.Status.ISSUED,
                is_active=True,
            )
            .order_by("id")
            .first()
        )
        if origin_invoice is None:
            raise ValidationError(
                "La venta no posee un documento emitido (Factura o Ticket POS) para respaldar la Nota Crédito de devolución."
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
                company_id=sale.company_id,
            ),
            user=user,
        )

        SaleSelector.attach_payment_totals([sale])
        pay_info = getattr(sale, "_cached_payment_info", {})

        return {
            "sale_id": sale.id_sale,
            "sale_number": sale.sale_number,
            "origin_invoice_id": origin_invoice.pk,
            "origin_invoice_number": origin_invoice.invoice_number,
            "credit_note": result["credit_note"],
            "inventory_movements": result["inventory_movements"],
            "refund_summary": result["refund_summary"],
            "sale_financial_summary": {
                "original_total": str(sale.total),
                "credit_notes_total": str(pay_info.get("credit_notes_total", "0.00")),
                "debit_notes_total": str(pay_info.get("debit_notes_total", "0.00")),
                "effective_total": str(pay_info.get("effective_total", sale.total)),
                "total_paid": str(pay_info.get("total_paid", "0.00")),
                "pending_balance": str(pay_info.get("pending_balance", "0.00")),
                "financial_status": pay_info.get("financial_status", ""),
            },
        }

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.core.exceptions.custom_exceptions import (
    InvalidInvoiceStateException,
    InvalidInvoiceTransitionException,
    InvoiceHasNoItemsException,
    InvoiceTemplateNotFoundException,
    ProductInactiveException,
)
from apps.core.services.base_service import BaseService
from apps.core.tenant import ensure_belongs_to_company
from apps.invoices.dto.invoice_dto import InvoiceCreateDTO, InvoiceUpdateDTO
from apps.invoices.models import Invoice, InvoiceItem, InvoiceTemplate
from apps.products.models import Product
from apps.purchases.models import Purchase
from apps.sales.models import Sale


class InvoiceService(BaseService[Invoice]):
    """
    Servicio encargado de la lógica de negocio de facturación.
    """

    def __init__(self):
        super().__init__(Invoice)

    @staticmethod
    @transaction.atomic
    def create_invoice(
        dto: InvoiceCreateDTO,
        company_id: int | None = None,
    ) -> Invoice:
        purchase, sale = InvoiceService._resolve_origin(dto)

        # Validar plantilla
        try:
            template = InvoiceTemplate.objects.get(pk=dto.template_id)
        except InvoiceTemplate.DoesNotExist:
            raise InvoiceTemplateNotFoundException()

        if not template.is_active:
            raise ValidationError("La plantilla seleccionada se encuentra inactiva.")

        # Validar items
        if not dto.items:
            raise InvoiceHasNoItemsException()

        # Determinar contexto de empresa (Tenant) sin permitir referencias cruzadas
        explicit_company_id = (
            company_id if company_id is not None else getattr(dto, "company_id", None)
        )
        if explicit_company_id is not None:
            if sale is not None:
                ensure_belongs_to_company(sale, explicit_company_id, label="La venta")
            if purchase is not None:
                ensure_belongs_to_company(
                    purchase, explicit_company_id, label="La compra"
                )

        resolved_company_id = explicit_company_id
        if not resolved_company_id:
            if sale and getattr(sale, "company_id", None):
                resolved_company_id = sale.company_id
            elif purchase and getattr(purchase, "company_id", None):
                resolved_company_id = purchase.company_id
            elif template and getattr(template, "company_id", None):
                resolved_company_id = template.company_id
        if not resolved_company_id:
            from apps.core.context import get_current_company_id

            resolved_company_id = get_current_company_id()

        if (
            resolved_company_id is not None
            and getattr(template, "company_id", None) is not None
        ):
            ensure_belongs_to_company(
                template, resolved_company_id, label="La plantilla de factura"
            )

        company_id = resolved_company_id

        if company_id and dto.document_type != Invoice.DocumentType.POS_TICKET:
            from apps.subscriptions.services.company_entitlement_service import (
                CompanyEntitlementService,
            )

            CompanyEntitlementService.enforce_quota(company_id, "invoices")

        # Chequear unicidad manual por race conditions dentro de la empresa
        inv_check = Invoice.objects.filter(invoice_number=dto.invoice_number)
        if company_id:
            inv_check = inv_check.filter(company_id=company_id)
        else:
            inv_check = inv_check.filter(company__isnull=True)
        if inv_check.exists():
            raise ValidationError("El número de factura ya existe.")

        # Obtener datos de la empresa activos y parámetros de facturación
        from apps.company_info.selectors.company_info_selector import (
            CompanyInfoSelector,
        )
        from apps.configuration.services.company_parameter_service import (
            CompanyParameterService,
        )
        from apps.configuration.services.monetary_service import MonetaryService

        company = CompanyInfoSelector.get_current(company_id=company_id)
        inv_cfg = CompanyParameterService.get_company_settings_bundle(
            company_id,
            ("INVOICE_NOTES", "INVOICE_FOOTER", "DECIMAL_PLACES", "ROUNDING_MODE"),
        )

        c_name = company.business_name if company else ""
        c_tax_id = company.tax_id if company else ""
        c_address = company.address if company else ""
        c_phone = company.phone or company.mobile if company else ""
        c_email = company.email if company else ""
        c_city = company.city if company and hasattr(company, "city") else ""
        c_receipt_footer = (
            company.receipt_footer
            if company and hasattr(company, "receipt_footer")
            else ""
        ) or str(inv_cfg.get("INVOICE_FOOTER") or "")
        effective_notes = (
            dto.notes
            if dto.notes and str(dto.notes).strip()
            else str(inv_cfg.get("INVOICE_NOTES") or "")
        )

        # Crear cabecera
        invoice = Invoice.objects.create(
            company_id=company_id,
            invoice_number=dto.invoice_number,
            document_type=dto.document_type,
            template=template,
            purchase=purchase,
            sale=sale,
            issue_date=dto.issue_date or timezone.now().date(),
            due_date=dto.due_date,
            notes=effective_notes,
            status=Invoice.Status.DRAFT,
            subtotal=Decimal("0.00"),
            discount=Decimal("0.00"),
            tax=Decimal("0.00"),
            total=Decimal("0.00"),
            company_name_snapshot=c_name,
            company_tax_id_snapshot=c_tax_id,
            company_address_snapshot=c_address,
            company_phone_snapshot=c_phone,
            company_email_snapshot=c_email,
            company_city_snapshot=c_city,
            company_receipt_footer_snapshot=c_receipt_footer,
        )

        subtotal_sum = Decimal("0.00")
        discount_sum = Decimal("0.00")
        tax_sum = Decimal("0.00")
        total_sum = Decimal("0.00")

        product_ids = [item_dto.product_id for item_dto in dto.items]
        prod_qs = Product.objects.filter(pk__in=product_ids)
        if company_id is not None:
            prod_qs = prod_qs.filter(company_id=company_id)
        products_by_id = {product.pk: product for product in prod_qs}

        for item_dto in dto.items:
            product = products_by_id.get(item_dto.product_id)
            if not product:
                raise ValidationError(
                    f"El producto con ID {item_dto.product_id} no existe."
                )

            if not product.is_active:
                raise ProductInactiveException(
                    f"El producto {product.name} está inactivo."
                )

            if item_dto.quantity <= Decimal("0.00"):
                raise ValidationError("La cantidad debe ser mayor a cero.")

            if item_dto.unit_price < Decimal("0.00"):
                raise ValidationError("El precio unitario no puede ser negativo.")

            line_subtotal = item_dto.quantity * item_dto.unit_price

            InvoiceItem.objects.create(
                invoice=invoice,
                product=product,
                quantity=item_dto.quantity,
                unit_price=item_dto.unit_price,
                discount=item_dto.discount,
                tax=item_dto.tax,
                subtotal=line_subtotal,
            )

            subtotal_sum += line_subtotal
            discount_sum += item_dto.discount
            tax_sum += item_dto.tax
            total_sum += line_subtotal - item_dto.discount + item_dto.tax

        if dto.discount < Decimal("0.00") or dto.tax < Decimal("0.00"):
            raise ValidationError(
                "El descuento y los impuestos de la factura no pueden ser negativos."
            )

        if dto.discount > subtotal_sum - discount_sum:
            raise ValidationError(
                "El descuento de la factura no puede superar el subtotal neto."
            )

        discount_sum += dto.discount
        tax_sum += dto.tax
        total_sum += dto.tax - dto.discount

        if total_sum < Decimal("0.00"):
            raise ValidationError("El total de la factura no puede ser negativo.")

        invoice.subtotal = MonetaryService.round_amount(
            subtotal_sum,
            company_id=company_id,
            decimal_places=inv_cfg.get("DECIMAL_PLACES"),
            rounding_mode=inv_cfg.get("ROUNDING_MODE"),
        )
        invoice.discount = MonetaryService.round_amount(
            discount_sum,
            company_id=company_id,
            decimal_places=inv_cfg.get("DECIMAL_PLACES"),
            rounding_mode=inv_cfg.get("ROUNDING_MODE"),
        )
        invoice.tax = MonetaryService.round_amount(
            tax_sum,
            company_id=company_id,
            decimal_places=inv_cfg.get("DECIMAL_PLACES"),
            rounding_mode=inv_cfg.get("ROUNDING_MODE"),
        )
        invoice.total = MonetaryService.round_amount(
            total_sum,
            company_id=company_id,
            decimal_places=inv_cfg.get("DECIMAL_PLACES"),
            rounding_mode=inv_cfg.get("ROUNDING_MODE"),
        )
        invoice.save(
            update_fields=["subtotal", "discount", "tax", "total", "updated_at"]
        )

        return invoice

    @staticmethod
    def _resolve_origin(dto: InvoiceCreateDTO) -> tuple[Purchase | None, Sale | None]:
        """
        Resuelve y valida el único origen empresarial de la factura.
        """

        has_purchase = dto.purchase_id is not None
        has_sale = dto.sale_id is not None

        if has_purchase == has_sale:
            raise ValidationError(
                "La factura debe estar relacionada exactamente con una compra o una venta."
            )

        if has_purchase:
            try:
                purchase = Purchase.objects.get(pk=dto.purchase_id)
            except Purchase.DoesNotExist as exception:
                raise ValidationError("La compra relacionada no existe.") from exception

            if dto.document_type != Invoice.DocumentType.PURCHASE_INVOICE:
                raise ValidationError(
                    "Las compras solo pueden generar facturas de compra."
                )

            return purchase, None

        try:
            sale = Sale.objects.get(pk=dto.sale_id)
        except Sale.DoesNotExist as exception:
            raise ValidationError("La venta relacionada no existe.") from exception

        if dto.document_type not in (
            Invoice.DocumentType.SALE_INVOICE,
            Invoice.DocumentType.POS_TICKET,
        ):
            raise ValidationError(
                "Las ventas solo pueden generar facturas de venta o tickets POS."
            )

        return None, sale

    @staticmethod
    @transaction.atomic
    def update_invoice(invoice: Invoice, dto: InvoiceUpdateDTO) -> Invoice:
        invoice = Invoice.objects.select_for_update(of=("self",)).get(pk=invoice.pk)
        if invoice.status != Invoice.Status.DRAFT:
            raise InvalidInvoiceStateException(
                "Solo se pueden actualizar facturas en estado Borrador (DRAFT)."
            )

        if dto.issue_date is not None:
            invoice.issue_date = dto.issue_date
        if dto.due_date is not None:
            invoice.due_date = dto.due_date
        if dto.notes is not None:
            invoice.notes = dto.notes

        invoice.save(update_fields=["issue_date", "due_date", "notes", "updated_at"])
        return invoice

    @staticmethod
    @transaction.atomic
    def issue_invoice(invoice: Invoice) -> Invoice:
        """
        Transita de DRAFT a ISSUED.
        """
        invoice = Invoice.objects.select_for_update(of=("self",)).get(pk=invoice.pk)
        if invoice.status != Invoice.Status.DRAFT:
            raise InvalidInvoiceTransitionException(
                "Solo las facturas en Borrador pueden ser emitidas."
            )

        if not invoice.items.exists():
            raise InvoiceHasNoItemsException()

        invoice.status = Invoice.Status.ISSUED
        invoice.save(update_fields=["status", "updated_at"])
        return invoice

    @staticmethod
    @transaction.atomic
    def cancel_invoice(
        invoice: Invoice,
        *,
        reason: str = "",
        allow_sale_linked: bool = False,
    ) -> Invoice:
        """
        Transita una factura emitida a CANCELLED.
        Si la factura pertenece a una venta completada, impide la anulación aislada
        salvo cuando es coordinada por SaleService (`allow_sale_linked=True`).
        """
        invoice = (
            Invoice.objects.select_for_update(of=("self",))
            .select_related("sale")
            .get(pk=invoice.pk)
        )
        if invoice.status == Invoice.Status.CANCELLED:
            raise InvalidInvoiceTransitionException(
                "La factura ya se encuentra anulada."
            )

        if invoice.status != Invoice.Status.ISSUED:
            raise InvalidInvoiceTransitionException(
                "Solo las facturas emitidas pueden ser anuladas."
            )

        if invoice.document_type in (
            Invoice.DocumentType.CREDIT_NOTE,
            Invoice.DocumentType.DEBIT_NOTE,
        ) and (
            getattr(invoice, "affects_inventory", False)
            or (getattr(invoice, "refunded_amount", Decimal("0.00")) or Decimal("0.00"))
            > Decimal("0.00")
        ):
            raise InvalidInvoiceTransitionException(
                "No se puede anular directamente una nota de ajuste con impacto en inventario o reembolso en tesorería."
            )

        sale = (
            Sale.objects.filter(pk=invoice.sale_id).first() if invoice.sale_id else None
        )

        if (
            not allow_sale_linked
            and sale is not None
            and invoice.sale.status == Sale.SaleStatus.COMPLETED
        ):
            raise InvalidInvoiceTransitionException(
                "No se puede anular directamente un documento vinculado a una venta completada. "
                "Anule la venta desde el módulo de Ventas para mantener la integridad de inventario, caja y tesorería."
            )

        update_fields = ["status", "updated_at"]
        clean_reason = (reason or "").strip()
        if clean_reason:
            stamp = timezone.localtime(timezone.now()).strftime("%Y-%m-%d %H:%M")
            note_line = f"[ANULACIÓN {stamp}]: {clean_reason}"
            invoice.notes = (
                f"{invoice.notes}\n{note_line}".strip() if invoice.notes else note_line
            )
            update_fields.append("notes")
            invoice._change_reason = clean_reason[:100]

        invoice.status = Invoice.Status.CANCELLED
        invoice.save(update_fields=update_fields)
        return invoice

    @staticmethod
    @transaction.atomic
    def deactivate_invoice(
        invoice: Invoice,
        *,
        allow_sale_linked: bool = False,
    ) -> None:
        """
        Borrado lógico de la factura (bloqueado si respalda una venta completada).
        """
        invoice = (
            Invoice.objects.select_for_update(of=("self",))
            .select_related("sale")
            .get(pk=invoice.pk)
        )
        if not invoice.is_active:
            raise ValidationError("La factura ya se encuentra desactivada.")

        if (
            not allow_sale_linked
            and invoice.status == Invoice.Status.ISSUED
            and invoice.sale_id is not None
            and invoice.sale is not None
            and invoice.sale.status == Sale.SaleStatus.COMPLETED
        ):
            raise InvalidInvoiceTransitionException(
                "No se puede eliminar un documento emitido vinculado a una venta completada."
            )

        InvoiceService().delete(invoice)

    @staticmethod
    @transaction.atomic
    def restore_invoice(invoice: Invoice) -> Invoice:
        """
        Restaura una factura previamente desactivada.
        """
        invoice = Invoice.all_objects.select_for_update(of=("self",)).get(pk=invoice.pk)
        if invoice.is_active:
            return invoice

        return InvoiceService().restore(invoice)

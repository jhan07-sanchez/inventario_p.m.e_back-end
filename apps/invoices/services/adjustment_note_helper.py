from __future__ import annotations

import logging
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.company_info.selectors.company_info_selector import CompanyInfoSelector
from apps.configuration.services.company_parameter_service import (
    CompanyParameterService,
)
from apps.core.exceptions.custom_exceptions import InvoiceTemplateNotFoundException
from apps.core.models.audit_log import AuditLog
from apps.core.models.company_sequence import CompanySequence
from apps.core.security.services.dashboard_metrics_service import (
    DashboardMetricsService,
)
from apps.core.services.company_sequence_service import CompanySequenceService
from apps.core.tenant import ensure_belongs_to_company
from apps.finance.services.finance_cache_service import FinanceCacheService
from apps.invoices.dto.invoice_template_dto import InvoiceTemplateCreateDTO
from apps.invoices.models import Invoice, InvoiceItem, InvoiceTemplate
from apps.invoices.selectors.invoice_template_selector import InvoiceTemplateSelector
from apps.invoices.services.invoice_template_service import InvoiceTemplateService
from apps.products.models import Product
from apps.purchases.models import Purchase
from apps.sales.models import Sale

logger = logging.getLogger(__name__)
TWO_DECIMALS = Decimal("0.01")


def quantize_money(value: Decimal | int | str | None) -> Decimal:
    """Cuantiza importes monetarios a 2 decimales usando ROUND_HALF_UP."""
    if value is None:
        return Decimal("0.00")
    dec = value if isinstance(value, Decimal) else Decimal(str(value))
    return dec.quantize(TWO_DECIMALS, rounding=ROUND_HALF_UP)


def lock_and_validate_origin_invoice(
    *,
    origin_invoice_id: int,
    company_id: int | None,
) -> tuple[Invoice, Sale | None, Purchase | None]:
    """
    Bloquea bajo `SELECT FOR UPDATE` la factura de origen y su venta o compra asociada,
    validando aislamiento multiempresa y estado emitido.
    """
    try:
        origin_invoice = (
            Invoice.objects.select_for_update(of=("self",))
            .get(pk=origin_invoice_id, is_active=True)
        )
    except Invoice.DoesNotExist as exc:
        raise ValidationError("El documento de origen no existe o está inactivo.") from exc

    if company_id is not None:
        ensure_belongs_to_company(
            origin_invoice, company_id, label="El documento de origen"
        )

    if origin_invoice.document_type in (
        Invoice.DocumentType.CREDIT_NOTE,
        Invoice.DocumentType.DEBIT_NOTE,
    ):
        raise ValidationError(
            "No es posible emitir una nota de ajuste sobre otra Nota Crédito o Nota Débito."
        )

    if origin_invoice.status != Invoice.Status.ISSUED:
        raise ValidationError(
            "Solo se pueden emitir Notas Crédito o Débito sobre documentos en estado Emitida (ISSUED)."
        )

    sale = None
    purchase = None
    if origin_invoice.sale_id:
        sale = (
            Sale.objects.select_for_update()
            .select_related("customer")
            .get(pk=origin_invoice.sale_id)
        )
        if not sale.is_active or sale.status == Sale.SaleStatus.CANCELLED:
            raise ValidationError(
                "La venta asociada al documento de origen se encuentra anulada o inactiva."
            )
        if sale.status != Sale.SaleStatus.COMPLETED:
            raise ValidationError(
                "La venta asociada debe estar completada para emitir notas de ajuste."
            )
    elif origin_invoice.purchase_id:
        purchase = (
            Purchase.objects.select_for_update()
            .select_related("supplier")
            .get(pk=origin_invoice.purchase_id)
        )
        if not purchase.is_active or purchase.status == Purchase.Status.CANCELLED:
            raise ValidationError(
                "La compra asociada al documento de origen se encuentra anulada o inactiva."
            )
        if purchase.status == Purchase.Status.DRAFT:
            raise ValidationError(
                "No se pueden emitir notas sobre compras en estado Borrador."
            )
    else:
        raise ValidationError("El documento de origen no tiene venta ni compra vinculada.")

    return origin_invoice, sale, purchase


def resolve_note_template(
    *,
    document_type: str,
    company_id: int | None,
    template_id: int | None = None,
) -> InvoiceTemplate:
    """
    Resuelve la plantilla del documento de ajuste y aprovisiona una plantilla base
    segura por defecto si la empresa aún no tiene plantilla para NC/ND.
    """
    if template_id is not None:
        try:
            template = InvoiceTemplate.objects.get(pk=template_id, is_active=True)
        except InvoiceTemplate.DoesNotExist as exc:
            raise InvoiceTemplateNotFoundException() from exc
        if template.document_type != document_type:
            raise ValidationError(
                "La plantilla seleccionada no corresponde al tipo de nota solicitado."
            )
        if company_id is not None and template.company_id is not None:
            ensure_belongs_to_company(template, company_id, label="La plantilla")
        return template

    resolved = InvoiceTemplateSelector.resolve_active_template(
        document_type, company_id=company_id
    )
    if resolved is not None:
        return resolved

    starter = InvoiceTemplateService.get_default_starter_template(document_type)
    return InvoiceTemplateService.create_template(
        InvoiceTemplateCreateDTO(
            name=starter["name"],
            document_type=document_type,
            header_content=starter["header_content"],
            body_content=starter["body_content"],
            footer_content=starter["footer_content"],
            is_default=True,
            company_id=company_id,
        ),
        company_id=company_id,
    )


def generate_note_number(
    *,
    company_id: int | None,
    document_type: str,
) -> str:
    """Genera un consecutivo transaccional independiente para NC o ND por empresa."""
    seq_type = (
        CompanySequence.DocumentType.CREDIT_NOTE
        if document_type == Invoice.DocumentType.CREDIT_NOTE
        else CompanySequence.DocumentType.DEBIT_NOTE
    )
    prefix = "NC" if document_type == Invoice.DocumentType.CREDIT_NOTE else "ND"
    if company_id is not None:
        _, doc_number = CompanySequenceService.get_next_number(
            company_id=company_id,
            document_type=seq_type,
            prefix=prefix,
            padding=6,
        )
        return doc_number
    stamp = timezone.now().strftime("%Y%m%d%H%M%S%f")
    return f"{prefix}-{stamp}"


def build_company_snapshot(company_id: int | None) -> dict[str, str]:
    company = CompanyInfoSelector.get_current(company_id=company_id)
    inv_cfg = CompanyParameterService.get_company_settings_bundle(
        company_id,
        ("INVOICE_FOOTER",),
    )
    return {
        "company_name_snapshot": company.business_name if company else "",
        "company_tax_id_snapshot": company.tax_id if company else "",
        "company_address_snapshot": company.address if company else "",
        "company_phone_snapshot": (company.phone or company.mobile) if company else "",
        "company_email_snapshot": company.email if company else "",
        "company_city_snapshot": (company.city if company and hasattr(company, "city") else ""),
        "company_receipt_footer_snapshot": (
            (company.receipt_footer if company and hasattr(company, "receipt_footer") else "")
            or str(inv_cfg.get("INVOICE_FOOTER") or "")
        ),
    }


def compute_and_persist_note_items(
    *,
    note_invoice: Invoice,
    items_dto: list[Any],
    company_id: int | None,
) -> tuple[Decimal, Decimal, Decimal, Decimal, dict[int, Product]]:
    """Valida, calcula en Decimal exacto y persiste los ítems de una nota."""
    if not items_dto:
        raise ValidationError("Debe incluir al menos un ítem o concepto en la nota.")

    product_ids = [item.product_id for item in items_dto if item.product_id is not None]
    products_by_id: dict[int, Product] = {}
    if product_ids:
        qs = Product.objects.filter(pk__in=product_ids)
        if company_id is not None:
            qs = qs.filter(company_id=company_id)
        products_by_id = {p.pk: p for p in qs}

    subtotal_sum = Decimal("0.00")
    discount_sum = Decimal("0.00")
    tax_sum = Decimal("0.00")

    for item in items_dto:
        product = None
        if item.product_id is not None:
            product = products_by_id.get(item.product_id)
            if not product:
                raise ValidationError(
                    f"El producto con ID {item.product_id} no existe en la empresa activa."
                )

        qty = quantize_money(item.quantity)
        unit_price = quantize_money(item.unit_price)
        discount = quantize_money(item.discount)
        tax = quantize_money(item.tax)

        if qty <= Decimal("0.00"):
            raise ValidationError("La cantidad de cada línea debe ser mayor a cero.")
        if unit_price < Decimal("0.00") or discount < Decimal("0.00") or tax < Decimal("0.00"):
            raise ValidationError("Los valores unitarios, descuentos e impuestos no pueden ser negativos.")

        description = (item.description or "").strip()
        if product is None and not description:
            raise ValidationError(
                "Los ítems sin producto asociado requieren una descripción del concepto."
            )
        if not description and product is not None:
            description = product.name[:255]

        line_subtotal = quantize_money(qty * unit_price)
        if discount > line_subtotal:
            raise ValidationError(
                f"El descuento (${discount}) no puede superar el subtotal de línea (${line_subtotal})."
            )

        InvoiceItem.objects.create(
            invoice=note_invoice,
            product=product,
            description=description[:255],
            quantity=qty,
            unit_price=unit_price,
            discount=discount,
            tax=tax,
            subtotal=line_subtotal,
        )
        subtotal_sum += line_subtotal
        discount_sum += discount
        tax_sum += tax

    subtotal_sum = quantize_money(subtotal_sum)
    discount_sum = quantize_money(discount_sum)
    tax_sum = quantize_money(tax_sum)
    total_sum = quantize_money(subtotal_sum - discount_sum + tax_sum)

    if total_sum <= Decimal("0.00"):
        raise ValidationError("El importe total de la nota debe ser mayor a cero.")

    note_invoice.subtotal = subtotal_sum
    note_invoice.discount = discount_sum
    note_invoice.tax = tax_sum
    note_invoice.total = total_sum
    note_invoice.save(update_fields=["subtotal", "discount", "tax", "total", "updated_at"])
    return subtotal_sum, discount_sum, tax_sum, total_sum, products_by_id


def build_partial_return_items(
    *,
    origin_invoice: Invoice,
    requested_items: list[dict[str, Any]],
) -> tuple[list[Any], str]:
    """
    Construye los `NoteItemInputDTO` para una devolución parcial a partir de los
    ítems del documento de origen, prorrateando descuento e impuestos con precisión
    Decimal y determinando si la devolución completa el 100% restante (FULL_RETURN)
    o es parcial (PARTIAL_RETURN).
    """
    from apps.invoices.dto.note_dto import NoteItemInputDTO
    from apps.invoices.selectors.invoice_adjustment_selector import (
        InvoiceAdjustmentSelector,
    )

    if not requested_items:
        raise ValidationError("Debe especificar al menos un producto a devolver.")

    orig_items = list(
        origin_invoice.items.select_related("product").filter(
            deleted_at__isnull=True, product_id__isnull=False
        )
    )
    if not orig_items:
        raise ValidationError(
            "El documento de origen no contiene líneas de producto para devolver."
        )

    orig_by_product: dict[int, dict[str, Any]] = {}
    for item in orig_items:
        pid = item.product_id
        entry = orig_by_product.setdefault(
            pid,
            {
                "product": item.product,
                "quantity": Decimal("0.00"),
                "subtotal": Decimal("0.00"),
                "discount": Decimal("0.00"),
                "tax": Decimal("0.00"),
            },
        )
        qty = item.quantity or Decimal("0.00")
        entry["quantity"] += qty
        entry["subtotal"] += item.subtotal or Decimal("0.00")
        entry["discount"] += item.discount or Decimal("0.00")
        entry["tax"] += item.tax or Decimal("0.00")

    returned_map = InvoiceAdjustmentSelector.get_origin_invoice_returned_quantities(
        origin_invoice.pk
    )
    note_totals = InvoiceAdjustmentSelector.get_origin_invoice_note_totals(
        origin_invoice.pk
    )

    orig_net_base = max(
        Decimal("0.01"),
        (origin_invoice.subtotal or Decimal("0.00"))
        - (origin_invoice.discount or Decimal("0.00")),
    )
    orig_header_tax = origin_invoice.tax or Decimal("0.00")
    remaining_credit_cap = max(
        Decimal("0.00"),
        (origin_invoice.total or Decimal("0.00")) - note_totals["credit_notes_total"],
    )

    built_items: list[NoteItemInputDTO] = []
    seen_pids: set[int] = set()
    req_qty_by_pid: dict[int, Decimal] = {}

    for raw in requested_items:
        pid = raw.get("product_id")
        if pid is None:
            raise ValidationError("Cada ítem a devolver debe indicar `product_id`.")
        pid = int(pid)
        if pid in seen_pids:
            raise ValidationError(
                f"El producto #{pid} está duplicado en la solicitud de devolución."
            )
        seen_pids.add(pid)

        qty = quantize_money(raw.get("quantity"))
        if qty <= Decimal("0.00"):
            raise ValidationError("La cantidad a devolver debe ser mayor a cero.")

        orig_entry = orig_by_product.get(pid)
        if not orig_entry or orig_entry["quantity"] <= Decimal("0.00"):
            raise ValidationError(
                f"El producto #{pid} no forma parte del documento {origin_invoice.invoice_number}."
            )

        already_ret = returned_map.get(pid, Decimal("0.00"))
        available_qty = orig_entry["quantity"] - already_ret
        if qty > available_qty:
            raise ValidationError(
                f"Cantidad solicitada ({qty}) para producto #{pid} excede el saldo devolvible ({available_qty})."
            )

        req_qty_by_pid[pid] = qty
        ratio = qty / orig_entry["quantity"]
        unit_price = quantize_money(orig_entry["subtotal"] / orig_entry["quantity"])
        line_subtotal = quantize_money(unit_price * qty)
        line_discount = quantize_money(orig_entry["discount"] * ratio)
        line_net = max(Decimal("0.00"), line_subtotal - line_discount)

        if orig_entry["tax"] > Decimal("0.00"):
            line_tax = quantize_money(orig_entry["tax"] * ratio)
        elif orig_header_tax > Decimal("0.00"):
            line_tax = quantize_money(orig_header_tax * (line_net / orig_net_base))
        else:
            line_tax = Decimal("0.00")

        built_items.append(
            NoteItemInputDTO(
                product_id=pid,
                description=orig_entry["product"].name[:255] if orig_entry["product"] else "",
                quantity=qty,
                unit_price=unit_price,
                discount=line_discount,
                tax=line_tax,
            )
        )

    is_full_remaining = all(
        (orig_entry["quantity"] - returned_map.get(pid, Decimal("0.00")) - req_qty_by_pid.get(pid, Decimal("0.00")))
        <= Decimal("0.00")
        for pid, orig_entry in orig_by_product.items()
    )

    computed_total = sum(
        (
            quantize_money(i.quantity * i.unit_price) - i.discount + i.tax
            for i in built_items
        ),
        Decimal("0.00"),
    )
    if (is_full_remaining and computed_total != remaining_credit_cap) or (
        computed_total > remaining_credit_cap
    ):
        delta = remaining_credit_cap - computed_total
        last = built_items[-1]
        adjusted_tax = max(Decimal("0.00"), quantize_money(last.tax + delta))
        built_items[-1] = NoteItemInputDTO(
            product_id=last.product_id,
            description=last.description,
            quantity=last.quantity,
            unit_price=last.unit_price,
            discount=last.discount,
            tax=adjusted_tax,
        )

    concept = (
        Invoice.NoteConcept.FULL_RETURN
        if is_full_remaining
        else Invoice.NoteConcept.PARTIAL_RETURN
    )
    return built_items, concept


def invalidate_financial_caches_for_origin(
    *,
    company_id: int | None,
    has_sale: bool,
    has_purchase: bool,
    affects_inventory: bool,
) -> None:
    if has_sale:
        DashboardMetricsService.invalidate_sales_cache(company_id=company_id)
    if has_purchase:
        DashboardMetricsService.invalidate_purchases_cache(company_id=company_id)
    if affects_inventory:
        DashboardMetricsService.invalidate_inventory_cache(company_id=company_id)
    if company_id is not None:
        FinanceCacheService.invalidate_dashboard_cache(company_id=company_id)


def record_note_audit(
    *,
    event: str,
    note_invoice: Invoice,
    origin_invoice: Invoice,
    user,
    extra_payload: dict[str, Any] | None = None,
) -> None:
    payload = {
        "event": event,
        "note_id": note_invoice.pk,
        "note_number": note_invoice.invoice_number,
        "document_type": note_invoice.document_type,
        "origin_invoice_id": origin_invoice.pk,
        "origin_invoice_number": origin_invoice.invoice_number,
        "sale_id": origin_invoice.sale_id,
        "purchase_id": origin_invoice.purchase_id,
        "concept": note_invoice.note_concept,
        "reason": note_invoice.adjustment_reason,
        "affects_inventory": note_invoice.affects_inventory,
        "subtotal": str(note_invoice.subtotal),
        "discount": str(note_invoice.discount),
        "tax": str(note_invoice.tax),
        "total": str(note_invoice.total),
        "refunded_amount": str(note_invoice.refunded_amount),
        "issued_at": timezone.now().isoformat(),
    }
    if extra_payload:
        payload.update(extra_payload)
    try:
        AuditLog.objects.create(
            user=user if getattr(user, "is_authenticated", False) else None,
            company_id=note_invoice.company_id,
            method="POST",
            path=f"/api/v1/invoices/{origin_invoice.pk}/adjustment-notes/",
            status_code=201,
            payload=payload,
        )
    except Exception:
        logger.warning(
            "No se pudo registrar AuditLog para nota %s.",
            note_invoice.invoice_number,
            exc_info=True,
        )

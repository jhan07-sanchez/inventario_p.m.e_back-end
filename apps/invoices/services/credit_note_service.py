from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.cash.dto.cash_movement_dto import CashMovementCreateDto
from apps.cash.models.cash_movement import CashMovement
from apps.cash.models.cash_session import CashSession
from apps.cash.selectors.cash_session_selector import CashSessionSelector
from apps.cash.services.cash_movement_service import CashMovementService
from apps.core.enums import PaymentMethod
from apps.core.exceptions.custom_exceptions import (
    CashSessionClosedException,
    FinancialAccountNotFoundException,
    InsufficientCashException,
)
from apps.finance.dto.financial_dto import FinancialMovementCreateDTO
from apps.finance.models.financial_account import FinancialAccount
from apps.finance.models.financial_movement import FinancialMovement
from apps.finance.services.financial_movement_service import FinancialMovementService
from apps.inventory.models import Inventory
from apps.inventory.services.inventory_service import InventoryService
from apps.invoices.dto.note_dto import CreditNoteCreateDTO
from apps.invoices.models import Invoice
from apps.invoices.selectors.invoice_adjustment_selector import (
    InvoiceAdjustmentSelector,
)
from apps.invoices.services.adjustment_note_helper import (
    build_company_snapshot,
    compute_and_persist_note_items,
    generate_note_number,
    invalidate_financial_caches_for_origin,
    lock_and_validate_origin_invoice,
    quantize_money,
    record_note_audit,
    resolve_note_template,
)
from apps.purchases.models import Purchase
from apps.purchases.selectors.purchase_selector import PurchaseSelector
from apps.sales.services.sale_payment_service import SalePaymentService


class CreditNoteService:
    """
    Servicio transaccional para emisión de Notas Crédito (CREDIT_NOTE) internas
    vinculadas a una factura de venta, ticket POS o factura de compra.

    IMPORTANTE: Las Notas Crédito generadas por este servicio son documentos
    comerciales/financieros internos y NO representan validación electrónica DIAN.
    """

    @staticmethod
    def _validate_reason(reason: str | None) -> str:
        clean = (reason or "").strip()
        if len(clean) < 5:
            raise ValidationError(
                "Debe indicar un motivo obligatorio de al menos 5 caracteres para emitir una Nota Crédito."
            )
        return clean[:255]

    @staticmethod
    def _validate_returnable_items(
        *,
        origin_invoice: Invoice,
        items_dto,
        affects_inventory: bool,
        purchase: Purchase | None,
    ) -> None:
        if affects_inventory and purchase is not None:
            if purchase.status not in (
                Purchase.Status.RECEIVED,
                Purchase.Status.COMPLETED,
            ):
                raise ValidationError(
                    "Solo se puede afectar inventario en devoluciones de compras ya recibidas (RECEIVED/COMPLETED)."
                )

        if affects_inventory and any(item.product_id is None for item in items_dto):
            raise ValidationError(
                "Todo ítem de una Nota Crédito que afecte inventario debe especificar un producto válido."
            )

        sold_by_product: dict[int, Decimal] = defaultdict(lambda: Decimal("0.00"))
        for orig_item in origin_invoice.items.filter(
            deleted_at__isnull=True, product_id__isnull=False
        ):
            sold_by_product[orig_item.product_id] += orig_item.quantity or Decimal("0.00")

        returned_by_product = (
            InvoiceAdjustmentSelector.get_origin_invoice_returned_quantities(
                origin_invoice.pk
            )
        )

        requested_by_product: dict[int, Decimal] = defaultdict(lambda: Decimal("0.00"))
        for item in items_dto:
            if item.product_id is not None:
                requested_by_product[item.product_id] += quantize_money(item.quantity)

        for pid, req_qty in requested_by_product.items():
            if pid not in sold_by_product:
                raise ValidationError(
                    f"El producto #{pid} no pertenece al documento de origen {origin_invoice.invoice_number}."
                )
            available_qty = sold_by_product[pid] - returned_by_product.get(
                pid, Decimal("0.00")
            )
            if req_qty > available_qty:
                raise ValidationError(
                    f"La cantidad solicitada ({req_qty}) para el producto #{pid} supera la disponible para ajuste/devolución ({available_qty})."
                )

    @staticmethod
    def _apply_inventory_adjustment(
        *,
        note_invoice: Invoice,
        origin_invoice: Invoice,
        items_dto,
        products_by_id: dict,
        is_sale: bool,
        reason: str,
        user,
    ) -> list[dict]:
        product_ids = sorted({item.product_id for item in items_dto if item.product_id})
        inventories = {
            inv.product_id: inv
            for inv in Inventory.objects.filter(
                product_id__in=product_ids, is_active=True
            )
            .select_for_update()
            .order_by("pk")
        }

        aggregated_qty: dict[int, Decimal] = defaultdict(lambda: Decimal("0.00"))
        for item in items_dto:
            if item.product_id:
                aggregated_qty[item.product_id] += quantize_money(item.quantity)

        movements_summary = []
        for pid in sorted(aggregated_qty.keys()):
            qty = aggregated_qty[pid]
            inventory = inventories.get(pid)
            if inventory is None:
                product = products_by_id.get(pid)
                p_label = product.code if product else f"#{pid}"
                raise ValidationError(
                    f"El producto {p_label} no cuenta con un inventario activo."
                )

            if is_sale:
                movement = InventoryService.register_entry(
                    inventory=inventory,
                    data={
                        "quantity": qty,
                        "reference": f"NC {note_invoice.invoice_number}",
                        "notes": (
                            f"Reingreso por Nota Crédito {note_invoice.invoice_number} "
                            f"(origen {origin_invoice.invoice_number}): {reason}"
                        ),
                    },
                    user=user,
                )
            else:
                if inventory.current_stock < qty:
                    product = products_by_id.get(pid)
                    p_label = product.name if product else f"#{pid}"
                    raise ValidationError(
                        f"Stock insuficiente para devolver '{p_label}' al proveedor. "
                        f"Disponible: {inventory.current_stock}, Solicitado: {qty}."
                    )
                movement = InventoryService.register_exit(
                    inventory=inventory,
                    data={
                        "quantity": qty,
                        "reference": f"NC {note_invoice.invoice_number}",
                        "notes": (
                            f"Salida por devolución a proveedor NC {note_invoice.invoice_number} "
                            f"(origen {origin_invoice.invoice_number}): {reason}"
                        ),
                    },
                    user=user,
                )
            movements_summary.append(
                {
                    "movement_id": movement.id_movement,
                    "product_id": pid,
                    "quantity": str(qty),
                    "movement_type": movement.movement_type,
                }
            )
        return movements_summary

    @staticmethod
    def _resolve_financial_account(
        *,
        company_id: int | None,
        payment_method: str,
        financial_account_id: int | None,
    ) -> FinancialAccount | None:
        if financial_account_id is not None:
            account = (
                FinancialAccount.objects.select_for_update()
                .filter(pk=financial_account_id, is_active=True)
                .first()
            )
            if not account or (
                company_id is not None and account.company_id != company_id
            ):
                raise FinancialAccountNotFoundException(
                    "La cuenta financiera especificada no existe o no pertenece a la empresa."
                )
            return account

        if company_id is None:
            return None

        account_type = (
            FinancialAccount.AccountType.CASH
            if PaymentMethod.is_cash(payment_method)
            else FinancialAccount.AccountType.BANK
        )
        account = (
            FinancialAccount.objects.filter(
                company_id=company_id,
                account_type=account_type,
                is_active=True,
            )
            .order_by("id_financial_account")
            .first()
        )
        if not account and account_type == FinancialAccount.AccountType.BANK:
            account = (
                FinancialAccount.objects.filter(
                    company_id=company_id,
                    account_type=FinancialAccount.AccountType.DIGITAL_WALLET,
                    is_active=True,
                )
                .order_by("id_financial_account")
                .first()
            )
        return account

    @classmethod
    def _execute_refund(
        cls,
        *,
        note_invoice: Invoice,
        origin_invoice: Invoice,
        sale,
        purchase: Purchase | None,
        dto: CreditNoteCreateDTO,
        reason: str,
        user,
    ) -> dict:
        company_id = note_invoice.company_id
        if sale is not None:
            completed_paid = SalePaymentService._get_paid_total(sale.pk)
            adj = InvoiceAdjustmentSelector.get_single_sale_adjustments(sale.pk)
            orig_total = sale.total or Decimal("0.00")
        else:
            completed_paid = PurchaseSelector.get_purchase_paid_total(
                purchase.pk, company_id=company_id
            )
            adj = InvoiceAdjustmentSelector.get_single_purchase_adjustments(purchase.pk)
            orig_total = purchase.total or Decimal("0.00")

        effective_total = max(
            Decimal("0.00"),
            orig_total - adj["credit_notes_total"] + adj["debit_notes_total"],
        )
        already_refunded = adj["refunded_notes_total"]
        excess_paid = max(
            Decimal("0.00"),
            completed_paid - already_refunded - effective_total,
        )
        refund_amount = min(excess_paid, note_invoice.total)

        if refund_amount <= Decimal("0.00"):
            raise ValidationError(
                "No existe saldo pagado excedente para reembolsar; la Nota Crédito redujo directamente el saldo pendiente."
            )

        refund_method = (dto.refund_method or "").strip() or (
            sale.payment_method
            if sale is not None and sale.payment_method != PaymentMethod.CREDIT
            else PaymentMethod.CASH
        )
        if refund_method not in PaymentMethod.values or refund_method == PaymentMethod.CREDIT:
            raise ValidationError(
                "El método de pago para el reembolso no es válido (no puede ser Crédito)."
            )

        is_cash = PaymentMethod.is_cash(refund_method)
        session = None
        if is_cash:
            if dto.cash_session_id:
                session = (
                    CashSession.objects.select_for_update()
                    .select_related("cash_register")
                    .filter(pk=dto.cash_session_id, is_active=True)
                    .first()
                )
                if not session or session.company_id != company_id:
                    raise ValidationError(
                        "La sesión de caja especificada no pertenece a la empresa activa."
                    )
            else:
                current = CashSessionSelector.get_current_session(
                    user, company_id=company_id
                )
                if current is not None:
                    session = (
                        CashSession.objects.select_for_update()
                        .select_related("cash_register")
                        .get(pk=current.pk)
                    )
            if session is None:
                raise CashSessionClosedException(
                    "Para reembolsar en efectivo debe tener una sesión de caja abierta."
                )
            if session.status != CashSession.SessionStatus.OPEN:
                raise CashSessionClosedException(
                    "No se permite registrar reembolsos en una sesión de caja cerrada."
                )
            if sale is not None and refund_amount > session.expected_balance:
                raise InsufficientCashException(
                    f"Efectivo insuficiente en caja (${session.expected_balance}) para reembolsar ${refund_amount}."
                )

        if session is not None:
            CashMovementService.create_movement(
                CashMovementCreateDto(
                    cash_session_id=session.pk,
                    payment_id=None,
                    amount=refund_amount,
                    movement_type=(
                        CashMovement.MovementType.OUT
                        if sale is not None
                        else CashMovement.MovementType.IN
                    ),
                    is_cash=is_cash,
                    reference=f"NC {note_invoice.invoice_number}",
                    description=(
                        f"Reembolso por Nota Crédito {note_invoice.invoice_number} "
                        f"(origen {origin_invoice.invoice_number}): {reason}"
                    ),
                )
            )

        account = cls._resolve_financial_account(
            company_id=company_id,
            payment_method=refund_method,
            financial_account_id=dto.financial_account_id,
        )
        fin_mov_id = None
        if account is not None:
            mov_type = (
                FinancialMovement.MovementType.OUTFLOW
                if sale is not None
                else FinancialMovement.MovementType.INFLOW
            )
            fin_mov = FinancialMovementService.record_movement(
                FinancialMovementCreateDTO(
                    account_id=account.id_financial_account,
                    movement_type=mov_type,
                    amount=refund_amount,
                    movement_date=timezone.localdate(),
                    description=(
                        f"Reembolso Nota Crédito {note_invoice.invoice_number} "
                        f"({origin_invoice.invoice_number})"
                    ),
                    reference=f"NC-{note_invoice.invoice_number}",
                    origin_type=FinancialMovement.OriginType.CREDIT_NOTE,
                    origin_id=note_invoice.pk,
                    payment_method=refund_method,
                    notes=reason,
                ),
                user=user,
                company_id=company_id,
            )
            fin_mov_id = fin_mov.id_financial_movement

        note_invoice.refunded_amount = refund_amount
        note_invoice.save(update_fields=["refunded_amount", "updated_at"])

        return {
            "refunded_amount": str(refund_amount),
            "refund_method": refund_method,
            "cash_session_id": session.pk if session else None,
            "financial_movement_id": fin_mov_id,
        }

    @classmethod
    @transaction.atomic
    def create_and_issue(
        cls,
        dto: CreditNoteCreateDTO,
        user=None,
    ) -> dict:
        """
        Emite transaccionalmente una Nota Crédito verificando aislamiento multiempresa,
        cantidades disponibles, límites de saldo, inventario y tesorería.
        """
        reason = cls._validate_reason(dto.reason)
        if dto.note_concept not in Invoice.NoteConcept.values:
            raise ValidationError("El concepto de la Nota Crédito no es válido.")

        origin_invoice, sale, purchase = lock_and_validate_origin_invoice(
            origin_invoice_id=dto.origin_invoice_id,
            company_id=dto.company_id,
        )
        company_id = origin_invoice.company_id

        cls._validate_returnable_items(
            origin_invoice=origin_invoice,
            items_dto=dto.items,
            affects_inventory=dto.affects_inventory,
            purchase=purchase,
        )

        template = resolve_note_template(
            document_type=Invoice.DocumentType.CREDIT_NOTE,
            company_id=company_id,
            template_id=dto.template_id,
        )
        doc_number = generate_note_number(
            company_id=company_id,
            document_type=Invoice.DocumentType.CREDIT_NOTE,
        )
        snapshot = build_company_snapshot(company_id)

        note_invoice = Invoice.objects.create(
            company_id=company_id,
            invoice_number=doc_number,
            document_type=Invoice.DocumentType.CREDIT_NOTE,
            status=Invoice.Status.ISSUED,
            issue_date=dto.issue_date or timezone.localdate(),
            template=template,
            purchase=purchase,
            sale=sale,
            origin_invoice=origin_invoice,
            adjustment_reason=reason,
            note_concept=dto.note_concept,
            affects_inventory=bool(dto.affects_inventory),
            refunded_amount=Decimal("0.00"),
            created_by=user if getattr(user, "is_authenticated", False) else None,
            notes=(dto.notes or "").strip() or reason,
            **snapshot,
        )

        _, _, _, total_sum, products_by_id = compute_and_persist_note_items(
            note_invoice=note_invoice,
            items_dto=dto.items,
            company_id=company_id,
        )

        # Validar que el acumulado de NC no supere el importe de la factura de origen
        note_totals = InvoiceAdjustmentSelector.get_origin_invoice_note_totals(
            origin_invoice.pk
        )
        if note_totals["credit_notes_total"] > (origin_invoice.total or Decimal("0.00")):
            raise ValidationError(
                f"El acumulado de Notas Crédito (${note_totals['credit_notes_total']}) supera el total del documento origen (${origin_invoice.total})."
            )

        inventory_movements = []
        if dto.affects_inventory:
            inventory_movements = cls._apply_inventory_adjustment(
                note_invoice=note_invoice,
                origin_invoice=origin_invoice,
                items_dto=dto.items,
                products_by_id=products_by_id,
                is_sale=(sale is not None),
                reason=reason,
                user=user,
            )

        refund_summary = None
        if dto.refund:
            refund_summary = cls._execute_refund(
                note_invoice=note_invoice,
                origin_invoice=origin_invoice,
                sale=sale,
                purchase=purchase,
                dto=dto,
                reason=reason,
                user=user,
            )

        record_note_audit(
            event="CREDIT_NOTE_ISSUED",
            note_invoice=note_invoice,
            origin_invoice=origin_invoice,
            user=user,
            extra_payload={
                "inventory_movements": inventory_movements,
                "refund_summary": refund_summary,
            },
        )
        invalidate_financial_caches_for_origin(
            company_id=company_id,
            has_sale=(sale is not None),
            has_purchase=(purchase is not None),
            affects_inventory=bool(dto.affects_inventory),
        )

        return {
            "credit_note": note_invoice,
            "inventory_movements": inventory_movements,
            "refund_summary": refund_summary,
            "total": str(total_sum),
        }

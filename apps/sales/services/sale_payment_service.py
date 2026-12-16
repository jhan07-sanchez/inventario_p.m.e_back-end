import logging
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from apps.cash.models.cash_movement import CashMovement
from apps.cash.models.cash_session import CashSession
from apps.cash.models.payment import Payment
from apps.cash.selectors.cash_session_selector import CashSessionSelector
from apps.core.enums import PaymentMethod, PaymentStatus
from apps.core.exceptions.custom_exceptions import (
    CashSessionClosedException,
    FinancialAccountNotFoundException,
    InsufficientCashException,
    InvalidSaleStateException,
    PaymentNotFoundException,
    SaleNotFoundException,
)
from apps.core.models.audit_log import AuditLog
from apps.core.security.services.dashboard_metrics_service import (
    DashboardMetricsService,
)
from apps.core.utils.transactions import run_post_commit
from apps.finance.dto.financial_dto import FinancialMovementCreateDTO
from apps.finance.models.financial_account import FinancialAccount
from apps.finance.models.financial_movement import FinancialMovement
from apps.finance.services.financial_movement_service import FinancialMovementService
from apps.invoices.selectors.invoice_adjustment_selector import (
    InvoiceAdjustmentSelector,
)
from apps.sales.dto.sale_dto import SalePayDto
from apps.sales.models.sale import Sale

logger = logging.getLogger(__name__)


def _format_customer_name(customer) -> str:
    if not customer:
        return "Consumidor Final"
    return (
        getattr(customer, "business_name", None)
        or f"{getattr(customer, 'first_name', '') or ''} {getattr(customer, 'last_name', '') or ''}".strip()
        or getattr(customer, "document_number", None)
        or f"Cliente #{customer.pk}"
    )


class SalePaymentService:
    """
    Servicio de dominio para recaudo de ventas, abonos parciales o totales
    de cartera (Cuentas por Cobrar), historial de pagos y reversiones auditables.
    """

    @staticmethod
    def _validate_and_normalize_amount(raw_amount) -> Decimal:
        if raw_amount is None or isinstance(raw_amount, bool):
            raise ValidationError("El monto del recaudo es obligatorio.")
        try:
            amount = (
                raw_amount
                if isinstance(raw_amount, Decimal)
                else Decimal(str(raw_amount))
            )
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ValidationError("El monto del recaudo no es válido.") from exc

        if not amount.is_finite() or amount <= Decimal("0.00"):
            raise ValidationError("El monto del recaudo debe ser mayor a cero.")

        exponent = amount.as_tuple().exponent
        if isinstance(exponent, int) and exponent < -2:
            raise ValidationError(
                "El monto del recaudo no puede tener más de 2 decimales."
            )
        return amount.quantize(Decimal("0.01"))

    @staticmethod
    def _validate_collection_method(payment_method: str) -> str:
        if payment_method not in PaymentMethod.values:
            raise ValidationError("El método de pago seleccionado no es válido.")
        if payment_method == PaymentMethod.CREDIT:
            raise ValidationError(
                "El método 'Crédito' no es válido para registrar un abono o recaudo."
            )
        return payment_method

    @staticmethod
    def _resolve_and_lock_sale(
        sale_id: int,
        company_id: int | None = None,
    ) -> Sale:
        try:
            sale = (
                Sale.objects.select_for_update()
                .select_related("customer")
                .get(pk=sale_id, is_active=True)
            )
        except Sale.DoesNotExist as exc:
            raise SaleNotFoundException() from exc

        if company_id is not None and sale.company_id != company_id:
            raise SaleNotFoundException()

        if sale.status != Sale.SaleStatus.COMPLETED:
            raise InvalidSaleStateException(
                f"Solo se pueden gestionar recaudos en ventas completadas (estado actual: {sale.get_status_display()})."
            )
        return sale

    @staticmethod
    def _get_paid_total(sale_id: int) -> Decimal:
        return Payment.objects.filter(
            sale_id=sale_id,
            status=PaymentStatus.COMPLETED,
            is_active=True,
        ).aggregate(total=Sum("amount"))["total"] or Decimal("0.00")

    @staticmethod
    def _validate_session_company(session: CashSession, sale: Sale) -> None:
        if (
            sale.company_id is not None or session.company_id is not None
        ) and session.company_id != sale.company_id:
            raise ValidationError(
                "La sesión de caja seleccionada no pertenece a la empresa de la venta."
            )
        reg_cid = getattr(session.cash_register, "company_id", None)
        if (
            sale.company_id is not None or reg_cid is not None
        ) and reg_cid != sale.company_id:
            raise ValidationError(
                "La caja registradora de la sesión no pertenece a la empresa de la venta."
            )

    @classmethod
    def _resolve_cash_session(
        cls,
        *,
        sale: Sale,
        user,
        cash_session_id: int | None,
        is_cash: bool,
    ) -> CashSession | None:
        if is_cash:
            if cash_session_id:
                try:
                    session = (
                        CashSession.objects.select_for_update()
                        .select_related("cash_register")
                        .get(pk=cash_session_id, is_active=True)
                    )
                except CashSession.DoesNotExist as exc:
                    raise ValidationError(
                        "La sesión de caja especificada no existe."
                    ) from exc
                cls._validate_session_company(session, sale)
                if (
                    user is not None
                    and session.user_id != getattr(user, "pk", None)
                    and not (
                        getattr(user, "is_staff", False)
                        or getattr(user, "is_superuser", False)
                    )
                ):
                    raise ValidationError(
                        "No tienes permiso para operar en la sesión de caja de otro usuario."
                    )
            else:
                current = CashSessionSelector.get_current_session(
                    user, company_id=sale.company_id
                )
                if not current:
                    raise CashSessionClosedException(
                        "Para registrar recaudos en efectivo debe tener una sesión de caja abierta."
                    )
                session = (
                    CashSession.objects.select_for_update()
                    .select_related("cash_register")
                    .get(pk=current.pk)
                )
                cls._validate_session_company(session, sale)

            if session.status != CashSession.SessionStatus.OPEN:
                raise CashSessionClosedException(
                    "No se pueden registrar movimientos en una sesión de caja cerrada."
                )
            return session

        if cash_session_id:
            session = (
                CashSession.objects.select_related("cash_register")
                .filter(
                    pk=cash_session_id,
                    is_active=True,
                    status=CashSession.SessionStatus.OPEN,
                )
                .first()
            )
            if session:
                cls._validate_session_company(session, sale)
            return session

        return CashSessionSelector.get_current_session(user, company_id=sale.company_id)

    @classmethod
    def _resolve_financial_account(
        cls,
        *,
        sale: Sale,
        payment_method: str,
        financial_account_id: int | None,
    ) -> FinancialAccount | None:
        if financial_account_id:
            account = FinancialAccount.objects.filter(
                pk=financial_account_id,
                is_active=True,
            ).first()
            if not account:
                raise FinancialAccountNotFoundException(
                    "La cuenta financiera especificada no existe o se encuentra inactiva."
                )
            if (
                sale.company_id is not None or account.company_id is not None
            ) and account.company_id != sale.company_id:
                raise FinancialAccountNotFoundException(
                    "La cuenta financiera especificada no pertenece a la empresa de la venta."
                )
            return account

        if not sale.company_id:
            return None

        target_type = (
            FinancialAccount.AccountType.CASH
            if PaymentMethod.is_cash(payment_method)
            else FinancialAccount.AccountType.BANK
        )
        account = (
            FinancialAccount.objects.filter(
                company_id=sale.company_id,
                account_type=target_type,
                is_active=True,
            )
            .order_by("id_financial_account")
            .first()
        )
        if not account and target_type == FinancialAccount.AccountType.BANK:
            account = (
                FinancialAccount.objects.filter(
                    company_id=sale.company_id,
                    account_type=FinancialAccount.AccountType.DIGITAL_WALLET,
                    is_active=True,
                )
                .order_by("id_financial_account")
                .first()
            )
        return account

    @classmethod
    @transaction.atomic
    def register_sale_payment(
        cls,
        sale_id: int,
        dto: SalePayDto,
        user,
        company_id: int | None = None,
    ) -> dict:
        """
        Registra un abono parcial o total a una venta completada (ej. venta a crédito).
        Impacta Payment, CashMovement (si hay caja abierta) y FinancialMovement.
        """
        amount = cls._validate_and_normalize_amount(dto.amount)
        payment_method = cls._validate_collection_method(dto.payment_method)
        sale = cls._resolve_and_lock_sale(sale_id, company_id=company_id)

        raw_paid = cls._get_paid_total(sale.pk)
        adj = InvoiceAdjustmentSelector.get_single_sale_adjustments(sale.pk)
        effective_total = max(
            Decimal("0.00"),
            (sale.total or Decimal("0.00"))
            - adj["credit_notes_total"]
            + adj["debit_notes_total"],
        )
        already_paid = max(Decimal("0.00"), raw_paid - adj["refunded_notes_total"])
        pending_balance = effective_total - already_paid
        if pending_balance <= Decimal("0.00"):
            raise ValidationError("Esta venta ya se encuentra pagada en su totalidad.")
        if amount > pending_balance:
            raise ValidationError(
                f"El monto del abono (${amount}) supera el saldo pendiente (${pending_balance})."
            )

        is_cash = PaymentMethod.is_cash(payment_method)
        session = cls._resolve_cash_session(
            sale=sale,
            user=user,
            cash_session_id=dto.cash_session_id,
            is_cash=is_cash,
        )
        account = cls._resolve_financial_account(
            sale=sale,
            payment_method=payment_method,
            financial_account_id=dto.financial_account_id,
        )

        customer_name = _format_customer_name(sale.customer)
        clean_ref = (dto.reference or "").strip()
        base_ref = f"ABONO {sale.sale_number}"
        full_ref = f"{base_ref} - {clean_ref}" if clean_ref else base_ref
        clean_notes = (dto.notes or "").strip()
        payment_notes = (
            clean_notes
            or f"Abono de cartera a venta {sale.sale_number} ({customer_name})"
        )

        payment = Payment.objects.create(
            sale=sale,
            purchase=None,
            amount=amount,
            payment_method=payment_method,
            status=PaymentStatus.COMPLETED,
            reference=full_ref[:100],
            notes=payment_notes,
        )

        cash_movement = None
        if session is not None:
            cash_movement = CashMovement.objects.create(
                cash_session=session,
                payment=payment,
                amount=amount,
                movement_type=CashMovement.MovementType.IN,
                is_cash=is_cash,
                reference=f"RECAUDO {sale.sale_number}"[:100],
                description=f"Abono de cliente ({customer_name}) - {sale.sale_number}",
            )
            if is_cash:
                session.expected_balance += amount
                session.save(update_fields=["expected_balance", "updated_at"])

        financial_movement = None
        if account is not None:
            financial_movement = FinancialMovementService.record_movement(
                dto=FinancialMovementCreateDTO(
                    account_id=account.id_financial_account,
                    movement_type=FinancialMovement.MovementType.INFLOW,
                    amount=amount,
                    payment_method=payment_method,
                    movement_date=timezone.localdate(),
                    description=f"Recaudo cartera {sale.sale_number} ({customer_name})"[
                        :255
                    ],
                    reference=f"PAY-{payment.id_payment}",
                    origin_type=FinancialMovement.OriginType.SALE,
                    origin_id=sale.id_sale,
                    notes=payment_notes,
                ),
                user=user,
                company_id=sale.company_id,
            )

        new_total_paid = already_paid + amount
        new_pending = max(Decimal("0.00"), sale.total - new_total_paid)
        financial_status = "PAID" if new_pending <= Decimal("0.00") else "PARTIAL"

        try:
            AuditLog.objects.create(
                user=user if getattr(user, "is_authenticated", False) else None,
                company_id=sale.company_id,
                method="POST",
                path=f"/api/v1/sales/{sale.pk}/pay/",
                status_code=201,
                payload={
                    "event": "SALE_PAYMENT_REGISTERED",
                    "sale_id": sale.pk,
                    "sale_number": sale.sale_number,
                    "payment_id": payment.pk,
                    "amount": str(amount),
                    "payment_method": payment_method,
                    "financial_status": financial_status,
                    "pending_balance": str(new_pending),
                },
            )
        except Exception:
            logger.warning(
                "No se pudo registrar AuditLog de recaudo venta #%s.",
                sale.pk,
                exc_info=True,
            )

        run_post_commit(
            lambda cid=sale.company_id: DashboardMetricsService.invalidate_sales_cache(
                company_id=cid
            ),
            defer_to_commit=False,
        )

        return {
            "payment_id": payment.id_payment,
            "sale_id": sale.id_sale,
            "sale_number": sale.sale_number,
            "amount_paid": str(payment.amount),
            "payment_method": payment.payment_method,
            "status": payment.status,
            "reference": payment.reference,
            "cash_movement_id": (
                cash_movement.id_cash_movement if cash_movement else None
            ),
            "financial_movement_id": (
                financial_movement.id_financial_movement if financial_movement else None
            ),
            "total_sale": str(sale.total),
            "total_paid": str(new_total_paid),
            "pending_balance": str(new_pending),
            "financial_status": financial_status,
            "is_fully_paid": new_pending <= Decimal("0.00"),
        }

    @classmethod
    @transaction.atomic
    def reverse_sale_payment(
        cls,
        sale_id: int,
        payment_id: int,
        reason: str,
        user,
        company_id: int | None = None,
        cash_session_id: int | None = None,
    ) -> dict:
        """
        Reversa de manera controlada y auditable un recaudo/abono registrado en una venta.
        Nunca sobrescribe ni elimina registros históricos; genera contra-movimiento en
        Tesorería y egreso de caja física solo si hay una sesión abierta aplicable.
        """
        clean_reason = (reason or "").strip()
        if len(clean_reason) < 5:
            raise ValidationError(
                "Debe indicar un motivo de al menos 5 caracteres para reversar el recaudo."
            )

        sale = cls._resolve_and_lock_sale(sale_id, company_id=company_id)

        try:
            payment = Payment.objects.select_for_update().get(
                pk=payment_id,
                sale=sale,
                is_active=True,
            )
        except Payment.DoesNotExist as exc:
            raise PaymentNotFoundException() from exc

        if payment.status in (PaymentStatus.CANCELLED, PaymentStatus.REFUNDED):
            raise ValidationError(
                "Este recaudo ya fue anulado o reversado previamente."
            )
        if payment.status != PaymentStatus.COMPLETED:
            raise ValidationError(
                "Solo pueden reversarse recaudos efectivamente completados."
            )

        is_cash = PaymentMethod.is_cash(payment.payment_method)
        orig_cash_mov = (
            CashMovement.objects.select_related("cash_session")
            .filter(
                payment=payment,
                movement_type=CashMovement.MovementType.IN,
                is_active=True,
            )
            .first()
        )

        # Resolver salida en caja únicamente sobre una sesión ABIERTA (nunca alterar cerradas)
        open_session = None
        if cash_session_id:
            try:
                candidate = (
                    CashSession.objects.select_for_update()
                    .select_related("cash_register")
                    .get(pk=cash_session_id, is_active=True)
                )
            except CashSession.DoesNotExist as exc:
                raise ValidationError(
                    "La sesión de caja especificada no existe."
                ) from exc
            cls._validate_session_company(candidate, sale)
            if candidate.status != CashSession.SessionStatus.OPEN:
                raise CashSessionClosedException(
                    "No se permite afectar una sesión de caja cerrada. Deje la devolución solo por Tesorería o seleccione una sesión abierta."
                )
            open_session = candidate
        elif (
            orig_cash_mov
            and orig_cash_mov.cash_session.status == CashSession.SessionStatus.OPEN
        ):
            open_session = (
                CashSession.objects.select_for_update()
                .select_related("cash_register")
                .get(pk=orig_cash_mov.cash_session_id)
            )
        elif orig_cash_mov and is_cash:
            # La sesión original está cerrada; si el usuario actual tiene sesión abierta, usarla
            current = CashSessionSelector.get_current_session(
                user, company_id=sale.company_id
            )
            if current:
                open_session = (
                    CashSession.objects.select_for_update()
                    .select_related("cash_register")
                    .get(pk=current.pk)
                )

        cash_reversal_mov = None
        if (
            open_session is not None
            and not CashMovement.objects.filter(
                payment=payment,
                movement_type=CashMovement.MovementType.OUT,
                is_active=True,
            ).exists()
        ):
            if is_cash and payment.amount > open_session.expected_balance:
                raise InsufficientCashException(
                    f"El monto a devolver (${payment.amount}) supera el efectivo disponible en caja (${open_session.expected_balance})."
                )
            cash_reversal_mov = CashMovement.objects.create(
                cash_session=open_session,
                payment=payment,
                amount=payment.amount,
                movement_type=CashMovement.MovementType.OUT,
                is_cash=is_cash,
                reference=f"REV-PAY-{payment.pk}"[:100],
                description=f"Reverso de recaudo pago #{payment.pk} ({sale.sale_number}): {clean_reason}",
            )
            if is_cash:
                open_session.expected_balance -= payment.amount
                open_session.save(update_fields=["expected_balance", "updated_at"])

        # Reversar el FinancialMovement exacto de este pago si existe
        fin_mov = (
            FinancialMovement.objects.select_for_update()
            .filter(
                origin_type=FinancialMovement.OriginType.SALE,
                origin_id=sale.id_sale,
                reference=f"PAY-{payment.id_payment}",
                status=FinancialMovement.MovementStatus.COMPLETED,
                is_active=True,
            )
            .first()
        )
        if fin_mov is None:
            # Compatibilidad con movimientos de venta única previa sin referencia PAY-{id}
            candidates = list(
                FinancialMovement.objects.select_for_update().filter(
                    origin_type=FinancialMovement.OriginType.SALE,
                    origin_id=sale.id_sale,
                    amount=payment.amount,
                    payment_method=payment.payment_method,
                    status=FinancialMovement.MovementStatus.COMPLETED,
                    is_active=True,
                )
            )
            if len(candidates) == 1:
                fin_mov = candidates[0]

        counter_fin_mov = None
        if fin_mov is not None:
            counter_fin_mov = FinancialMovementService.reverse_movement(
                movement_id=fin_mov.pk,
                reason=f"Reverso abono #{payment.pk} venta {sale.sale_number}: {clean_reason}",
                user=user,
                company_id=sale.company_id,
                allow_commercial_origin=True,
            )

        stamp = timezone.localtime(timezone.now()).strftime("%Y-%m-%d %H:%M")
        username = getattr(user, "username", "sistema")
        note_line = f"[REVERSO {stamp} por {username}]: {clean_reason}"
        payment.notes = (
            f"{payment.notes}\n{note_line}".strip() if payment.notes else note_line
        )
        payment.status = PaymentStatus.REFUNDED
        payment._change_reason = clean_reason[:100]
        payment.save(update_fields=["status", "notes", "updated_at"])

        new_total_paid = cls._get_paid_total(sale.pk)
        new_pending = max(Decimal("0.00"), sale.total - new_total_paid)
        financial_status = (
            "PAID"
            if new_pending <= Decimal("0.00")
            else ("PARTIAL" if new_total_paid > Decimal("0.00") else "PENDING")
        )

        try:
            AuditLog.objects.create(
                user=user if getattr(user, "is_authenticated", False) else None,
                company_id=sale.company_id,
                method="POST",
                path=f"/api/v1/sales/{sale.pk}/payments/{payment.pk}/reverse/",
                status_code=200,
                payload={
                    "event": "SALE_PAYMENT_REVERSED",
                    "sale_id": sale.pk,
                    "sale_number": sale.sale_number,
                    "payment_id": payment.pk,
                    "amount": str(payment.amount),
                    "reason": clean_reason,
                    "closed_original_session_preserved": bool(
                        orig_cash_mov
                        and orig_cash_mov.cash_session.status
                        == CashSession.SessionStatus.CLOSED
                    ),
                    "cash_reversal_movement_id": (
                        cash_reversal_mov.pk if cash_reversal_mov else None
                    ),
                    "financial_counter_movement_id": (
                        counter_fin_mov.pk if counter_fin_mov else None
                    ),
                },
            )
        except Exception:
            logger.warning(
                "No se pudo registrar AuditLog de reverso pago #%s.",
                payment.pk,
                exc_info=True,
            )

        return {
            "payment_id": payment.id_payment,
            "sale_id": sale.id_sale,
            "sale_number": sale.sale_number,
            "status": payment.status,
            "reason": clean_reason,
            "cash_movement_id": cash_reversal_mov.pk if cash_reversal_mov else None,
            "financial_counter_movement_id": (
                counter_fin_mov.pk if counter_fin_mov else None
            ),
            "total_sale": str(sale.total),
            "total_paid": str(new_total_paid),
            "pending_balance": str(new_pending),
            "financial_status": financial_status,
        }

    @staticmethod
    def get_sale_payment_summary(
        sale_id: int,
        company_id: int | None = None,
    ) -> dict:
        try:
            qs = (
                Sale.objects.select_related("customer")
                .prefetch_related("invoices")
                .filter(pk=sale_id, is_active=True)
            )
            if company_id is not None:
                qs = qs.filter(company_id=company_id)
            sale = qs.get()
        except Sale.DoesNotExist as exc:
            raise SaleNotFoundException() from exc

        payments = list(
            Payment.objects.filter(sale_id=sale.pk, is_active=True).order_by(
                "-created_at"
            )
        )
        raw_paid = sum(
            (p.amount for p in payments if p.status == PaymentStatus.COMPLETED),
            Decimal("0.00"),
        )
        adj = InvoiceAdjustmentSelector.get_single_sale_adjustments(sale.pk)
        effective_total = max(
            Decimal("0.00"),
            (sale.total or Decimal("0.00"))
            - adj["credit_notes_total"]
            + adj["debit_notes_total"],
        )
        total_paid = max(Decimal("0.00"), raw_paid - adj["refunded_notes_total"])
        pending_balance = (
            Decimal("0.00")
            if sale.status == Sale.SaleStatus.CANCELLED
            else max(Decimal("0.00"), effective_total - total_paid)
        )

        due_dates = [
            inv.due_date
            for inv in sale.invoices.all()
            if inv.is_active and inv.due_date is not None
        ]
        due_date = min(due_dates) if due_dates else None
        today = timezone.localdate()
        is_overdue = bool(
            due_date
            and due_date < today
            and pending_balance > Decimal("0.00")
            and sale.status == Sale.SaleStatus.COMPLETED
        )

        if sale.status == Sale.SaleStatus.CANCELLED:
            has_refund = any(p.status == PaymentStatus.REFUNDED for p in payments)
            financial_status = "REFUNDED" if has_refund else "CANCELLED"
        elif pending_balance <= Decimal("0.00") and (
            effective_total > Decimal("0.00")
            or adj["credit_notes_total"] > Decimal("0.00")
        ):
            financial_status = "PAID"
        elif total_paid > Decimal("0.00"):
            financial_status = "PARTIAL"
        elif is_overdue:
            financial_status = "OVERDUE"
        else:
            financial_status = "PENDING"

        return {
            "sale_id": sale.id_sale,
            "sale_number": sale.sale_number,
            "customer_id": sale.customer_id,
            "customer_name": _format_customer_name(sale.customer),
            "sale_status": sale.status,
            "payment_method": sale.payment_method,
            "due_date": str(due_date) if due_date else None,
            "is_overdue": is_overdue,
            "total_sale": str(effective_total),
            "original_total": str(sale.total),
            "credit_notes_total": str(adj["credit_notes_total"]),
            "debit_notes_total": str(adj["debit_notes_total"]),
            "total_paid": str(total_paid),
            "pending_balance": str(pending_balance),
            "financial_status": financial_status,
            "is_fully_paid": pending_balance <= Decimal("0.00"),
            "payments": [
                {
                    "payment_id": p.id_payment,
                    "amount": str(p.amount),
                    "payment_method": p.payment_method,
                    "payment_method_display": p.get_payment_method_display(),
                    "status": p.status,
                    "status_display": p.get_status_display(),
                    "is_credit_commitment": (
                        p.payment_method == PaymentMethod.CREDIT
                        and p.status == PaymentStatus.PENDING
                    ),
                    "can_reverse": (
                        sale.status == Sale.SaleStatus.COMPLETED
                        and p.status == PaymentStatus.COMPLETED
                    ),
                    "reference": p.reference,
                    "notes": p.notes,
                    "created_at": p.created_at,
                }
                for p in payments
            ],
        }

from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.cash.models.cash_movement import CashMovement
from apps.cash.models.cash_session import CashSession
from apps.cash.models.payment import Payment
from apps.cash.selectors.cash_session_selector import CashSessionSelector
from apps.core.enums import PaymentMethod
from apps.core.exceptions.custom_exceptions import (
    CashSessionClosedException,
    FinancialAccountNotFoundException,
    InsufficientCashException,
    PurchaseNotFoundException,
)
from apps.finance.dto.financial_dto import FinancialMovementCreateDTO
from apps.finance.models.financial_account import FinancialAccount
from apps.finance.models.financial_movement import FinancialMovement
from apps.finance.services.financial_movement_service import FinancialMovementService
from apps.purchases.dto.purchase_dto import PurchasePayDTO
from apps.purchases.models.purchase import Purchase
from apps.purchases.selectors.purchase_selector import PurchaseSelector


class PurchasePaymentService:
    """
    Servicio para la integración financiera de compras con el sistema de caja,
    pagos y tesorería. Permite liquidar compras a proveedores en efectivo
    (con impacto en arqueo de caja) o mediante cuentas financieras bancarias.
    """

    @staticmethod
    def _validate_and_normalize_amount(raw_amount) -> Decimal:
        """Valida que el monto sea un Decimal positivo con escala máxima de 2 decimales."""
        if raw_amount is None or isinstance(raw_amount, bool):
            raise ValidationError("El monto del pago es obligatorio.")
        try:
            amount = (
                raw_amount
                if isinstance(raw_amount, Decimal)
                else Decimal(str(raw_amount))
            )
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ValidationError("El monto del pago no es un número válido.") from exc

        if not amount.is_finite():
            raise ValidationError("El monto del pago no es un número válido.")
        if amount <= Decimal("0.00"):
            raise ValidationError("El monto del pago debe ser mayor a cero.")

        exponent = amount.as_tuple().exponent
        if isinstance(exponent, int) and exponent < -2:
            raise ValidationError(
                "El monto del pago no puede tener más de 2 decimales."
            )

        return amount.quantize(Decimal("0.01"))

    @staticmethod
    def _validate_payment_method(payment_method: str) -> str:
        """Valida que el método de pago exista y sea válido para liquidar una compra."""
        if payment_method not in PaymentMethod.values:
            raise ValidationError("El método de pago seleccionado no es válido.")
        if payment_method == PaymentMethod.CREDIT:
            raise ValidationError(
                "El método de pago 'Crédito' no es válido para registrar un pago o abono a proveedor."
            )
        return payment_method

    @staticmethod
    def _resolve_and_lock_purchase(
        purchase_id: int,
        company_id: int | None = None,
    ) -> Purchase:
        """Obtiene y bloquea la compra validando su empresa, proveedor y estado."""
        try:
            qs = Purchase.objects.select_for_update().select_related("supplier")
            purchase = qs.get(pk=purchase_id, is_active=True)
        except Purchase.DoesNotExist as exc:
            raise PurchaseNotFoundException() from exc

        if company_id is not None and purchase.company_id != company_id:
            raise PurchaseNotFoundException()

        if (
            purchase.supplier_id
            and purchase.company_id is not None
            and getattr(purchase.supplier, "company_id", None) is not None
            and purchase.supplier.company_id != purchase.company_id
        ):
            raise ValidationError(
                "El proveedor asociado no pertenece a la empresa de la compra."
            )

        if purchase.status in (Purchase.Status.DRAFT, Purchase.Status.CANCELLED):
            raise ValidationError(
                f"No se pueden registrar pagos en compras en estado {purchase.get_status_display()}."
            )

        return purchase

    @staticmethod
    def _validate_session_company(
        session: CashSession,
        purchase: Purchase,
    ) -> None:
        """Verifica que la sesión y su caja pertenezcan a la empresa de la compra."""
        purchase_company_id = getattr(purchase, "company_id", None)
        session_company_id = getattr(session, "company_id", None)
        register_company_id = getattr(session.cash_register, "company_id", None)

        if (purchase_company_id is not None or session_company_id is not None) and (
            session_company_id != purchase_company_id
        ):
            raise ValidationError(
                "La sesión de caja seleccionada no pertenece a la empresa de la compra."
            )
        if (purchase_company_id is not None or register_company_id is not None) and (
            register_company_id != purchase_company_id
        ):
            raise ValidationError(
                "La caja registradora de la sesión no pertenece a la empresa de la compra."
            )

    @classmethod
    def _resolve_cash_session(
        cls,
        *,
        dto: PurchasePayDTO,
        purchase: Purchase,
        user,
        amount: Decimal,
        is_cash: bool,
    ) -> CashSession | None:
        """
        Resuelve y valida la sesión de caja.
        Para efectivo exige sesión abierta, caja activa y saldo suficiente bajo bloqueo.
        Para métodos electrónicos asocia opcionalmente la sesión abierta de la empresa
        sin afectar el efectivo físico.
        """
        if is_cash:
            if dto.cash_session_id:
                try:
                    session = (
                        CashSession.objects.select_for_update()
                        .select_related("cash_register")
                        .get(pk=dto.cash_session_id, is_active=True)
                    )
                except CashSession.DoesNotExist as exc:
                    raise ValidationError(
                        "La sesión de caja especificada no existe."
                    ) from exc

                cls._validate_session_company(session, purchase)

                if (
                    user is not None
                    and session.user_id != getattr(user, "pk", None)
                    and not (
                        getattr(user, "is_staff", False)
                        or getattr(user, "is_superuser", False)
                    )
                ):
                    raise ValidationError(
                        "No tienes permiso para registrar egresos en la sesión de caja de otro usuario."
                    )
            else:
                current = CashSessionSelector.get_current_session(
                    user, company_id=purchase.company_id
                )
                if not current:
                    raise CashSessionClosedException(
                        "Para realizar pagos a proveedores en efectivo debe tener una sesión de caja abierta."
                    )
                session = (
                    CashSession.objects.select_for_update()
                    .select_related("cash_register")
                    .get(pk=current.pk)
                )
                cls._validate_session_company(session, purchase)

            if session.status != CashSession.SessionStatus.OPEN:
                raise CashSessionClosedException(
                    "No se pueden registrar salidas en una sesión de caja cerrada."
                )

            if not session.cash_register or not session.cash_register.is_active:
                raise ValidationError(
                    "La caja registradora asociada a la sesión se encuentra inactiva."
                )

            if amount > session.expected_balance:
                raise InsufficientCashException(
                    f"El monto a pagar (${amount}) supera el efectivo disponible en caja (${session.expected_balance})."
                )
            return session

        if dto.cash_session_id:
            session = (
                CashSession.objects.select_related("cash_register")
                .filter(
                    pk=dto.cash_session_id,
                    is_active=True,
                    status=CashSession.SessionStatus.OPEN,
                )
                .first()
            )
            if session:
                cls._validate_session_company(session, purchase)
            return session

        return CashSessionSelector.get_current_session(
            user, company_id=purchase.company_id
        )

    @staticmethod
    def _get_supplier_name(purchase: Purchase) -> str:
        """Retorna el nombre legible del proveedor asociado a la compra."""
        supplier = getattr(purchase, "supplier", None)
        if not supplier:
            return f"Proveedor #{purchase.supplier_id}"
        return (
            supplier.business_name
            or f"{supplier.first_name or ''} {supplier.last_name or ''}".strip()
            or supplier.document_number
            or f"Proveedor #{purchase.supplier_id}"
        )

    @classmethod
    def _record_electronic_financial_movement(
        cls,
        *,
        dto: PurchasePayDTO,
        purchase: Purchase,
        amount: Decimal,
        payment_method: str,
        supplier_name: str,
        full_ref: str,
        payment_notes: str,
        user,
        effective_company_id: int | None,
    ) -> FinancialMovement:
        """
        Valida y registra el egreso en la cuenta financiera seleccionada
        garantizando aislamiento multiempresa y disponibilidad de fondos.
        """
        if not dto.financial_account_id:
            raise ValidationError(
                "Debe seleccionar una cuenta financiera (Banco/Caja) para realizar pagos electrónicos."
            )

        account = FinancialAccount.objects.filter(
            pk=dto.financial_account_id,
            is_active=True,
        ).first()
        if account is None:
            raise FinancialAccountNotFoundException(
                "La cuenta financiera especificada no existe o se encuentra inactiva."
            )

        if (
            effective_company_id is not None or account.company_id is not None
        ) and account.company_id != effective_company_id:
            raise FinancialAccountNotFoundException(
                "La cuenta financiera especificada no pertenece a la empresa de la compra."
            )

        return FinancialMovementService.record_movement(
            dto=FinancialMovementCreateDTO(
                account_id=dto.financial_account_id,
                movement_type=FinancialMovement.MovementType.OUTFLOW,
                amount=amount,
                payment_method=payment_method,
                movement_date=timezone.localdate(),
                description=f"Pago a proveedor: {supplier_name} (Compra #{purchase.id_purchase})",
                reference=full_ref[:100],
                origin_type=FinancialMovement.OriginType.PURCHASE,
                origin_id=purchase.id_purchase,
                notes=payment_notes,
            ),
            user=user,
            company_id=effective_company_id,
        )

    @classmethod
    @transaction.atomic
    def pay_purchase(
        cls,
        purchase_id: int,
        dto: PurchasePayDTO,
        user,
        company_id: int | None = None,
    ) -> dict:
        """
        Registra un pago parcial o total a proveedor de forma atómica y concurrentemente segura.
        """
        amount = cls._validate_and_normalize_amount(dto.amount)
        payment_method = cls._validate_payment_method(dto.payment_method)
        purchase = cls._resolve_and_lock_purchase(purchase_id, company_id=company_id)

        effective_company_id = (
            company_id
            if company_id is not None
            else getattr(purchase, "company_id", None)
        )

        total_already_paid = PurchaseSelector.get_purchase_paid_total(
            purchase.id_purchase,
            company_id=effective_company_id,
        )
        pending_balance = purchase.total - total_already_paid
        if amount > pending_balance:
            raise ValidationError(
                f"El monto a pagar (${amount}) supera el saldo pendiente de la compra (${pending_balance})."
            )

        is_cash = PaymentMethod.is_cash(payment_method)
        session = cls._resolve_cash_session(
            dto=dto,
            purchase=purchase,
            user=user,
            amount=amount,
            is_cash=is_cash,
        )

        clean_ref = (dto.reference or "").strip()
        base_ref = f"COMPRA #{purchase.id_purchase}"
        full_ref = f"{base_ref} - {clean_ref}" if clean_ref else base_ref

        supplier_name = cls._get_supplier_name(purchase)
        clean_notes = (dto.notes or "").strip()
        payment_notes = (
            clean_notes or f"Pago de compra #{purchase.id_purchase} a {supplier_name}"
        )

        # Ejecutar primero el movimiento financiero en tesorería para validar cuenta y saldo bajo lock
        financial_movement = None
        if not is_cash:
            financial_movement = cls._record_electronic_financial_movement(
                dto=dto,
                purchase=purchase,
                amount=amount,
                payment_method=payment_method,
                supplier_name=supplier_name,
                full_ref=full_ref,
                payment_notes=payment_notes,
                user=user,
                effective_company_id=effective_company_id,
            )

        payment = Payment.objects.create(
            sale=None,
            purchase=purchase,
            amount=amount,
            payment_method=payment_method,
            status=Payment.PaymentStatus.COMPLETED,
            reference=full_ref[:100],
            notes=payment_notes,
        )

        cash_movement = None
        if session is not None:
            cash_movement = CashMovement.objects.create(
                cash_session=session,
                payment=payment,
                amount=amount,
                movement_type=CashMovement.MovementType.OUT,
                is_cash=is_cash,
                reference=f"PAGO COMPRA #{purchase.id_purchase}",
                description=f"Pago a proveedor: {supplier_name}",
            )

            if is_cash:
                session.expected_balance -= amount
                session.save(update_fields=["expected_balance", "updated_at"])

        new_total_paid = total_already_paid + amount
        new_pending_balance = purchase.total - new_total_paid

        return {
            "payment_id": payment.id_payment,
            "purchase_id": purchase.id_purchase,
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
            "total_purchase": str(purchase.total),
            "total_paid": str(new_total_paid),
            "pending_balance": str(new_pending_balance),
            "is_fully_paid": new_pending_balance <= Decimal("0.00"),
        }

    @staticmethod
    def get_purchase_payment_summary(
        purchase_id: int,
        company_id: int | None = None,
    ) -> dict:
        try:
            qs = Purchase.objects.select_related("supplier").filter(
                pk=purchase_id, is_active=True
            )
            if company_id is not None:
                qs = qs.filter(company_id=company_id)
            purchase = qs.get()
        except Purchase.DoesNotExist as exc:
            raise PurchaseNotFoundException() from exc

        effective_company_id = (
            company_id
            if company_id is not None
            else getattr(purchase, "company_id", None)
        )

        payments = Payment.objects.filter(
            PurchaseSelector.get_purchase_payment_filter(
                purchase.id_purchase,
                company_id=effective_company_id,
            ),
            is_active=True,
        ).order_by("-created_at")

        total_paid = PurchaseSelector.get_purchase_paid_total(
            purchase.id_purchase,
            company_id=effective_company_id,
        )
        pending_balance = purchase.total - total_paid

        return {
            "purchase_id": purchase.id_purchase,
            "supplier_name": PurchasePaymentService._get_supplier_name(purchase),
            "purchase_status": purchase.status,
            "total_purchase": str(purchase.total),
            "total_paid": str(total_paid),
            "pending_balance": str(
                pending_balance if pending_balance > 0 else Decimal("0.00")
            ),
            "is_fully_paid": total_paid >= purchase.total,
            "payments": [
                {
                    "payment_id": p.id_payment,
                    "amount": str(p.amount),
                    "payment_method": p.payment_method,
                    "payment_method_display": p.get_payment_method_display(),
                    "status": p.status,
                    "reference": p.reference,
                    "notes": p.notes,
                    "created_at": p.created_at,
                }
                for p in payments
            ],
        }

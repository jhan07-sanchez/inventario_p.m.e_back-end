from decimal import Decimal

from django.db import transaction

from apps.cash.dto.cash_movement_dto import CashMovementCreateDto
from apps.cash.models.cash_movement import CashMovement
from apps.cash.models.cash_session import CashSession
from apps.cash.models.payment import Payment
from apps.core.exceptions.custom_exceptions import (
    CashSessionClosedException,
    CashSessionNotFoundException,
    InsufficientCashException,
    InvalidCashAmountException,
    PaymentNotFoundException,
)
from apps.core.services.base_service import BaseService
from apps.core.tenant import ensure_belongs_to_company


class CashMovementService(BaseService[CashMovement]):
    """
    Servicio para registrar movimientos de caja.
    """

    def __init__(self):
        super().__init__(CashMovement)

    @staticmethod
    @transaction.atomic
    def create_movement(dto: CashMovementCreateDto) -> CashMovement:
        try:
            session = CashSession.objects.select_for_update().get(
                pk=dto.cash_session_id
            )
        except CashSession.DoesNotExist:
            raise CashSessionNotFoundException()

        if session.status != CashSession.SessionStatus.OPEN:
            raise CashSessionClosedException(
                "No se pueden registrar movimientos en una sesión cerrada."
            )

        payment = None
        if dto.payment_id:
            try:
                payment = Payment.objects.select_related("sale", "purchase").get(
                    pk=dto.payment_id
                )
            except Payment.DoesNotExist:
                raise PaymentNotFoundException()

            if payment.sale_id is not None:
                ensure_belongs_to_company(
                    payment.sale,
                    session.company_id,
                    label="La venta asociada al pago",
                )
            if payment.purchase_id is not None:
                ensure_belongs_to_company(
                    payment.purchase,
                    session.company_id,
                    label="La compra asociada al pago",
                )
            existing_movement = (
                CashMovement.all_objects.select_related("cash_session")
                .filter(payment_id=payment.pk)
                .exclude(cash_session__company_id=session.company_id)
                .first()
            )
            if existing_movement is not None:
                ensure_belongs_to_company(
                    existing_movement,
                    session.company_id,
                    label="El pago",
                )

        if dto.amount <= Decimal("0.00"):
            raise InvalidCashAmountException(
                "El monto del movimiento debe ser mayor a cero."
            )

        if dto.is_cash and dto.movement_type == CashMovement.MovementType.OUT:
            if dto.amount > session.expected_balance:
                raise InsufficientCashException(
                    f"El monto del retiro (${dto.amount}) supera el efectivo disponible en caja (${session.expected_balance})."
                )

        movement = CashMovement.objects.create(
            cash_session=session,
            payment=payment,
            amount=dto.amount,
            movement_type=dto.movement_type,
            is_cash=dto.is_cash,
            reference=dto.reference,
            description=dto.description,
        )

        if dto.is_cash:
            if dto.movement_type == CashMovement.MovementType.IN:
                session.expected_balance += dto.amount
            elif dto.movement_type == CashMovement.MovementType.OUT:
                session.expected_balance -= dto.amount

            session.save(update_fields=["expected_balance", "updated_at"])

        return movement

import logging
from decimal import Decimal

from django.db import models, transaction
from django.utils import timezone

from apps.cash.dto.cash_session_dto import CashSessionCloseDto, CashSessionOpenDto
from apps.cash.models.cash_movement import CashMovement
from apps.cash.models.cash_register import CashRegister
from apps.cash.models.cash_session import CashSession
from apps.core.exceptions.custom_exceptions import (
    CashRegisterAlreadyOpenException,
    CashRegisterNotFoundException,
    CashSessionAlreadyOpenException,
    CashSessionClosedException,
    CashSessionNotFoundException,
    InvalidCashAmountException,
)
from apps.core.services.base_service import BaseService
from apps.core.tenant import ensure_belongs_to_company

logger = logging.getLogger(__name__)


class CashSessionService(BaseService[CashSession]):
    """
    Servicio para manejar la lógica de las sesiones de caja.
    """

    def __init__(self):
        super().__init__(CashSession)

    @staticmethod
    @transaction.atomic
    def open_session(
        dto: CashSessionOpenDto,
        user,
        company_id: int | None = None,
    ) -> CashSession:
        try:
            register = CashRegister.objects.select_for_update().get(
                pk=dto.cash_register_id, is_active=True
            )
        except CashRegister.DoesNotExist:
            raise CashRegisterNotFoundException()

        if company_id is not None:
            ensure_belongs_to_company(
                register, company_id, label="La caja registradora"
            )
        else:
            company_id = getattr(register, "company_id", None)

        if CashSession.objects.filter(
            company_id=company_id,
            user=user,
            status=CashSession.SessionStatus.OPEN,
            is_active=True,
        ).exists():
            raise CashSessionAlreadyOpenException()

        if CashSession.objects.filter(
            cash_register=register,
            status=CashSession.SessionStatus.OPEN,
            is_active=True,
        ).exists():
            raise CashRegisterAlreadyOpenException()

        if dto.opening_balance < Decimal("0.00"):
            raise InvalidCashAmountException(
                "El efectivo inicial no puede ser negativo."
            )

        session = CashSession.objects.create(
            company_id=company_id,
            cash_register=register,
            user=user,
            opening_balance=dto.opening_balance,
            expected_balance=dto.opening_balance,
            status=CashSession.SessionStatus.OPEN,
            notes=dto.notes,
        )

        try:
            from apps.notifications.services import NotificationService

            reg_name = getattr(register, "name", "Caja")
            user_name = getattr(user, "username", "Usuario")
            NotificationService().notify_cash_session_opened(
                register_name=reg_name,
                user_name=user_name,
                company_id=company_id,
                origin_id=str(session.pk),
            )
        except Exception:
            logger.warning(
                "Error al notificar apertura de sesión de caja #%s.",
                session.pk,
                exc_info=True,
            )

        return session

    @staticmethod
    @transaction.atomic
    def close_session(
        session: CashSession,
        dto: CashSessionCloseDto,
    ) -> CashSession:
        try:
            # Bloqueo pesimista para sincronizar con movimientos concurrentes de venta
            session = CashSession.objects.select_for_update().get(pk=session.pk)
        except CashSession.DoesNotExist:
            raise CashSessionNotFoundException()

        if session.status != CashSession.SessionStatus.OPEN:
            raise CashSessionClosedException()

        if dto.counted_balance < Decimal("0.00"):
            raise InvalidCashAmountException(
                "El efectivo contado no puede ser negativo."
            )

        # Recálculo exacto del saldo esperado en base a movimientos reales en efectivo
        cash_in = session.movements.filter(
            is_active=True,
            is_cash=True,
            movement_type=CashMovement.MovementType.IN,
        ).aggregate(total=models.Sum("amount"))["total"] or Decimal("0.00")
        cash_out = session.movements.filter(
            is_active=True,
            is_cash=True,
            movement_type=CashMovement.MovementType.OUT,
        ).aggregate(total=models.Sum("amount"))["total"] or Decimal("0.00")
        real_expected = session.opening_balance + cash_in - cash_out
        session.expected_balance = real_expected

        session.end_time = timezone.now()
        session.counted_balance = dto.counted_balance
        session.difference = dto.counted_balance - session.expected_balance
        session.status = CashSession.SessionStatus.CLOSED

        notes_parts = []
        if session.notes:
            notes_parts.append(session.notes)
        if dto.notes:
            notes_parts.append(f"Cierre: {dto.notes}")
        if dto.denominations:
            import json

            notes_parts.append(f"DENOMINATIONS: {json.dumps(dto.denominations)}")

        session.notes = "\n".join(notes_parts).strip()

        session.save(
            update_fields=[
                "end_time",
                "expected_balance",
                "counted_balance",
                "difference",
                "status",
                "notes",
                "updated_at",
            ]
        )

        if session.difference != Decimal("0.00"):
            try:
                from apps.notifications.services import NotificationService

                reg_name = getattr(session.cash_register, "name", "Caja")
                NotificationService().notify_cash_session_closed_difference(
                    register_name=reg_name,
                    difference=float(session.difference),
                    company_id=session.company_id,
                    origin_id=str(session.pk),
                )
            except Exception:
                logger.warning(
                    "Error al notificar diferencia en cierre de sesión de caja #%s.",
                    session.pk,
                    exc_info=True,
                )

        return session

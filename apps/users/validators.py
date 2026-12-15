from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.utils.translation import gettext_lazy as _

document_number_validator = RegexValidator(
    regex=r"^[0-9]+$", message="El número de documento solo puede contener numeros."
)


class DynamicPasswordLengthValidator:
    """
    Validador de contraseña que lee la longitud mínima desde la configuración
    de la empresa (PASSWORD_MIN_LENGTH) o los Parámetros Globales.
    """

    @staticmethod
    def _resolve_min_length(user=None) -> int:
        from apps.configuration.services.company_parameter_service import (
            CompanyParameterService,
        )
        from apps.configuration.services.global_parameter_service import (
            GlobalParameterService,
        )
        from apps.core.context import get_current_company_id

        company_id = get_current_company_id()
        if not company_id and user is not None and hasattr(user, "memberships"):
            cids = list(
                user.memberships.filter(
                    is_active=True,
                    status="ACTIVE",
                    company__is_active=True,
                ).values_list("company_id", flat=True)[:2]
            )
            if len(cids) == 1:
                company_id = cids[0]

        global_min = GlobalParameterService.get_typed_value(
            "SECURITY_PASSWORD_MIN_LENGTH", default=8
        )
        val = CompanyParameterService.get_typed_value(
            "PASSWORD_MIN_LENGTH",
            company_id=company_id,
            default=global_min,
        )
        try:
            return max(6, int(val))
        except (TypeError, ValueError):
            return 8

    def validate(self, password, user=None):
        min_length = self._resolve_min_length(user=user)

        if len(password) < min_length:
            raise ValidationError(
                _("La contraseña debe tener al menos %(min_length)d caracteres."),
                code="password_too_short",
                params={"min_length": min_length},
            )

    def get_help_text(self):
        min_length = self._resolve_min_length()
        return _("Su contraseña debe contener al menos %(min_length)d caracteres.") % {
            "min_length": min_length
        }

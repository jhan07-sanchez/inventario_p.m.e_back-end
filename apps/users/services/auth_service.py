import logging
from datetime import timedelta

from django.contrib.auth import authenticate
from django.utils import timezone
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken

from apps.configuration.services.global_parameter_service import GlobalParameterService
from apps.core.exceptions.custom_exceptions import (
    AccountLockedException,
    InvalidCredentialsException,
    InvalidTokenException,
    NoActiveRoleException,
    NoPermissionsException,
    UserInactiveException,
)
from apps.core.models.audit_log import AuditLog
from apps.core.security.services import PermissionService
from apps.users.dto import LoginResult, MeResult
from apps.users.models import User

logger = logging.getLogger(__name__)


def _log_saas_auth_event(
    *,
    user: User | None,
    event: str,
    path: str,
    status_code: int,
    payload: dict,
) -> None:
    """Registra eventos de autenticación relevantes del equipo interno SaaS sin exponer secretos."""
    if not user or not (
        getattr(user, "is_staff", False) or getattr(user, "is_superuser", False)
    ):
        return
    try:
        AuditLog.objects.create(
            user=user,
            company=None,
            method="POST",
            path=path,
            status_code=status_code,
            payload={"security_event": event, **payload},
        )
    except Exception:
        logger.warning(
            "No se pudo registrar evento de auditoría Auth SaaS: %s",
            event,
            exc_info=True,
        )


class AuthService:
    """
    Servicio encargado exclusivamente de la autenticación de usuarios.

    Responsabilidades:
        - Autenticar credenciales.
        - Validar estado del usuario, roles y permisos efectivos.
        - Generar y gestionar tokens JWT.
        - Gestionar bloqueo por intentos fallidos y expiración dinámica.
    """

    @staticmethod
    def login(email: str, password: str) -> LoginResult:
        """
        Autentica un usuario y genera los tokens JWT.
        """
        # 1. Autenticamos las credenciales primero (mitigación de enumeración de usuarios y timing attacks)
        authenticated_user = authenticate(email=email, password=password)

        if authenticated_user is None:
            # Manejo de intentos fallidos solo si el usuario existe en BD
            user = User.objects.filter(email=email).first()
            if user:
                user.failed_login_attempts += 1
                max_attempts = GlobalParameterService.get_typed_value(
                    "SECURITY_MAX_LOGIN_ATTEMPTS", default=5
                )

                if user.failed_login_attempts >= max_attempts:
                    # Bloqueo por 15 minutos
                    user.lockout_until = timezone.now() + timedelta(minutes=15)
                    user.failed_login_attempts = 0

                user.save(update_fields=["failed_login_attempts", "lockout_until"])
                _log_saas_auth_event(
                    user=user,
                    event="SAAS_LOGIN_FAILED",
                    path="/api/v1/auth/login/",
                    status_code=401,
                    payload={
                        "username": user.username,
                        "attempts": user.failed_login_attempts,
                        "locked": bool(user.lockout_until),
                    },
                )

            raise InvalidCredentialsException()

        # 2. Verificamos si la cuenta está bloqueada temporalmente tras autenticación
        if authenticated_user.is_locked_out:
            remaining_time = authenticated_user.lockout_until - timezone.now()
            remaining_minutes = max(1, int(remaining_time.total_seconds() / 60))
            _log_saas_auth_event(
                user=authenticated_user,
                event="SAAS_LOGIN_LOCKED",
                path="/api/v1/auth/login/",
                status_code=403,
                payload={"remaining_minutes": remaining_minutes},
            )
            raise AccountLockedException(remaining_minutes=remaining_minutes)

        # 3. Login Exitoso: Reiniciar intentos fallidos y actualizar last_login
        authenticated_user.failed_login_attempts = 0
        authenticated_user.lockout_until = None
        authenticated_user.last_login = timezone.now()
        authenticated_user.save(
            update_fields=["failed_login_attempts", "lockout_until", "last_login"]
        )

        # 5. Validaciones de negocio estandar
        if not authenticated_user.is_active:
            raise UserInactiveException()

        if not PermissionService.has_any_active_role(authenticated_user):
            raise NoActiveRoleException()

        effective_permissions = PermissionService.get_effective_permissions(
            authenticated_user
        )

        if not PermissionService.has_any_permission(effective_permissions):
            raise NoPermissionsException()

        # 6. Generación del Token Dinámico
        refresh = RefreshToken.for_user(authenticated_user)

        # Leemos el parámetro del tiempo desde la empresa única (si aplica) o configuración global
        from apps.configuration.services.company_parameter_service import (
            CompanyParameterService,
        )

        active_company_id = None
        if hasattr(authenticated_user, "memberships"):
            active_cids = list(
                authenticated_user.memberships.filter(
                    is_active=True,
                    status="ACTIVE",
                    company__is_active=True,
                ).values_list("company_id", flat=True)[:2]
            )
            if len(active_cids) == 1:
                active_company_id = active_cids[0]

        timeout_minutes = CompanyParameterService.get_typed_value(
            "SESSION_TIMEOUT_MINUTES",
            company_id=active_company_id,
            default=GlobalParameterService.get_typed_value(
                "SECURITY_SESSION_TIMEOUT_MINUTES", default=30
            ),
        )
        try:
            timeout_minutes = max(5, int(timeout_minutes))
        except (TypeError, ValueError):
            timeout_minutes = 30

        # Sobreescribimos la expiración del Access Token sobre la instancia real emitida
        access_token = refresh.access_token
        access_token.set_exp(lifetime=timedelta(minutes=timeout_minutes))

        _log_saas_auth_event(
            user=authenticated_user,
            event="SAAS_LOGIN_SUCCESS",
            path="/api/v1/auth/login/",
            status_code=200,
            payload={
                "username": authenticated_user.username,
                "is_staff": bool(authenticated_user.is_staff),
                "is_superuser": bool(authenticated_user.is_superuser),
            },
        )

        return LoginResult(
            user=authenticated_user,
            access_token=str(access_token),
            refresh_token=str(refresh),
        )

    @staticmethod
    def me(user: User) -> MeResult:
        """
        Retorna la información del usuario autenticado.
        """
        return MeResult(user=user)

    @staticmethod
    def refresh_token(validated_data: dict) -> dict:
        """Genera un nuevo Access Token a partir de un Refresh Token válido."""

        refresh_token = validated_data.get("refresh")
        from rest_framework.exceptions import ValidationError
        from rest_framework_simplejwt.serializers import TokenRefreshSerializer

        try:
            serializer = TokenRefreshSerializer(data={"refresh": refresh_token})
            serializer.is_valid(raise_exception=True)
            return serializer.validated_data
        except (TokenError, ValidationError):
            raise InvalidTokenException()

    @staticmethod
    def logout(refresh_token: str, user: User) -> None:
        """Invalida un Refresh Token incluyéndolo en la Blacklist."""

        try:
            token = RefreshToken(refresh_token)

            from rest_framework_simplejwt.settings import api_settings

            user_id_claim = api_settings.USER_ID_CLAIM

            if str(token.payload.get(user_id_claim)) != str(user.id_user):
                raise InvalidTokenException()

            token.blacklist()
            _log_saas_auth_event(
                user=user,
                event="SAAS_LOGOUT",
                path="/api/v1/auth/logout/",
                status_code=200,
                payload={"username": user.username},
            )
        except TokenError:
            # Según RFC 7009, revocar un token ya revocado o inválido debe retornar 200 OK.
            pass

    @staticmethod
    def activate_account(uidb64: str, token: str, new_password: str) -> User:
        """
        Establece la contraseña inicial de una cuenta usando un token único temporal
        (ej. propietario de nueva empresa provisionada por SaaS Admin).
        """
        from django.contrib.auth.password_validation import validate_password
        from django.contrib.auth.tokens import default_token_generator
        from django.utils.encoding import force_str
        from django.utils.http import urlsafe_base64_decode

        from apps.core.exceptions import BusinessException

        try:
            uid = force_str(urlsafe_base64_decode(uidb64))
            user = User.objects.filter(pk=uid, is_active=True).first()
        except Exception:
            user = None

        if not user or not default_token_generator.check_token(user, token):
            raise BusinessException(
                "El enlace de activación es inválido o ya expiró.",
                code="INVALID_ACTIVATION_TOKEN",
            )

        validate_password(new_password, user=user)
        user.set_password(new_password)
        user.failed_login_attempts = 0
        user.lockout_until = None
        user.save(update_fields=["password", "failed_login_attempts", "lockout_until"])

        try:
            AuditLog.objects.create(
                user=user,
                company=None,
                method="POST",
                path="/api/v1/auth/activate-account/",
                status_code=200,
                payload={
                    "security_event": "TENANT_OWNER_ACTIVATED",
                    "user_id": user.id_user,
                    "username": user.username,
                },
            )
        except Exception:
            logger.warning(
                "No se pudo registrar auditoría de activación.", exc_info=True
            )

        return user

from rest_framework.permissions import BasePermission

from apps.core.security.services.permission_service import PermissionService


class IsSaaSSuperuser(BasePermission):
    """
    Permiso exclusivo para el Propietario / Superadministrador del SaaS.
    Requerido para operaciones de máxima criticidad:
    - Administración del equipo interno de la plataforma.
    - Asignación y revocación de privilegios administrativos.
    - Configuración central de infraestructura.
    """

    message = "Acceso denegado. Se requieren privilegios del Propietario de la plataforma (Superadministrador)."

    def has_permission(self, request, view):
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.is_active
            and request.user.is_superuser
        )


class IsSaaSAdmin(BasePermission):
    """
    Permiso base para acceso al panel de administración SaaS:
    - Superadministradores (acceso completo).
    - Personal interno autorizado (is_staff=True con rol global SaaS activo y
      al menos un permiso efectivo 'saas.*').

    Deniega terminantemente a usuarios empresariales o clientes del ERP (Fail-Secure).
    """

    message = "Acceso denegado. Se requieren privilegios de administración SaaS."

    def has_permission(self, request, view):
        user = getattr(request, "user", None)
        if not (user and user.is_authenticated and user.is_active):
            return False

        # Permitir finalizar sesión de soporte si el token presenta claim de impersonación
        if getattr(request, "auth", None) and hasattr(request.auth, "get"):
            if (
                request.auth.get("is_impersonated", False)
                and getattr(view, "action", None) == "end_impersonate"
            ):
                return True

        if user.is_superuser:
            return True

        # Personal interno: is_staff=True debe poseer rol global activo y permiso saas.*
        if user.is_staff:
            has_global_role = user.user_roles.filter(
                role__company__isnull=True,
                role__is_active=True,
            ).exists()
            if not has_global_role:
                return False
            return PermissionService.has_any_saas_permission(user)

        return False


def HasSaaSPermission(permission_code: str):
    """
    Factory que genera una clase dinámica de permiso para una operación administrativa específica.
    Superusuarios siempre tienen acceso concedido.
    Personal interno debe tener rol global activo y el código de permiso SaaS concedido.
    """

    class DynamicSaaSPermission(BasePermission):
        message = (
            f"Acceso denegado. No posee el permiso administrativo '{permission_code}'."
        )

        def has_permission(self, request, view):
            user = getattr(request, "user", None)
            if not (user and user.is_authenticated and user.is_active):
                return False

            if user.is_superuser:
                return True

            if not user.is_staff:
                return False

            if not user.user_roles.filter(
                role__company__isnull=True,
                role__is_active=True,
            ).exists():
                return False

            # Validar permiso a nivel de sistema (company_id=None)
            return PermissionService.user_has_permission(
                user=user,
                permission_code=permission_code,
                company_id=None,
            )

    DynamicSaaSPermission.__name__ = (
        f"HasSaaSPermission_{permission_code.replace('.', '_')}"
    )
    return DynamicSaaSPermission


def HasAnySaaSPermission(*permission_codes: str):
    """
    Factory que autoriza si el personal interno SaaS posee al menos uno de los códigos indicados.
    """

    class DynamicAnySaaSPermission(BasePermission):
        message = "Acceso denegado. No posee permisos suficientes para esta operación."

        def has_permission(self, request, view):
            user = getattr(request, "user", None)
            if not (user and user.is_authenticated and user.is_active):
                return False

            if user.is_superuser:
                return True

            if not user.is_staff:
                return False

            if not user.user_roles.filter(
                role__company__isnull=True,
                role__is_active=True,
            ).exists():
                return False

            return any(
                PermissionService.user_has_permission(
                    user=user,
                    permission_code=code,
                    company_id=None,
                )
                for code in permission_codes
            )

    DynamicAnySaaSPermission.__name__ = "HasAnySaaSPermission"
    return DynamicAnySaaSPermission

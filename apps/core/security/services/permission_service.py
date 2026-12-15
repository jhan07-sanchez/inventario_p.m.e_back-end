"""
inventario-pme Permission Service
============================

Servicio de dominio responsable de calcular los permisos efectivos
de un usuario a partir de sus roles activos, y de construir la
estructura de navegación filtrada.

Responsabilidades (Single Responsibility):
    - Fusionar permisos de múltiples roles (unión lógica OR).
    - Consultar si un usuario posee un permiso específico.
    - Generar la navegación dinámica basada en permisos.

Este servicio NO conoce detalles de serialización, vistas ni JWT.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from apps.core.security.registry import SecurityRegistry

if TYPE_CHECKING:
    from apps.users.models import Role, User


from django.conf import settings
from django.core.cache import cache


class PermissionService:
    """
    Servicio centralizado para la resolución de permisos
    efectivos en todo el ERP.
    """

    GLOBAL_EPOCH_KEY = "perm_epoch_global"

    @classmethod
    def _get_epoch(cls, key: str) -> int:
        val = cache.get(key)
        if isinstance(val, int):
            return val
        return 0

    @classmethod
    def _bump_epoch(cls, key: str) -> int:
        new_val = cls._get_epoch(key) + 1
        timeout = getattr(settings, "CACHE_TIMEOUTS", {}).get("permissions", 600)
        cache.set(key, new_val, timeout=max(timeout * 10, 86400))
        return new_val

    @classmethod
    def _company_epoch_key(cls, company_id: int) -> str:
        return f"perm_epoch_c_{company_id}"

    @classmethod
    def _get_cache_version_tuple(cls, company_id: int | None) -> tuple[int, int]:
        g_ver = cls._get_epoch(cls.GLOBAL_EPOCH_KEY)
        c_ver = (
            cls._get_epoch(cls._company_epoch_key(company_id))
            if company_id is not None
            else 0
        )
        return (g_ver, c_ver)

    @staticmethod
    def invalidate_user_cache(
        user_id: int | None = None,
        company_id: int | None = None,
    ) -> None:
        """
        Invalida el caché de permisos de forma granular sin borrar toda la caché global
        (preserva throttling, sesiones y cachés de otras empresas).
        """
        if user_id is not None and company_id is not None:
            cache.delete(f"user_permissions_{user_id}_{company_id}")
            cache.delete(f"user_permissions_{user_id}_{company_id}_ver")
            cache.delete(f"user_permissions_{user_id}")
            cache.delete(f"user_permissions_{user_id}_ver")
        elif user_id is not None:
            from apps.users.models import CompanyMembership

            company_ids = list(
                CompanyMembership.all_objects.filter(user_id=user_id).values_list(
                    "company_id", flat=True
                )
            )
            cache.delete(f"user_permissions_{user_id}")
            if company_ids:
                cache.delete(f"user_permissions_{user_id}_ver")
                for cid in company_ids:
                    cache.delete(f"user_permissions_{user_id}_{cid}")
                    cache.delete(f"user_permissions_{user_id}_{cid}_ver")
        elif company_id is not None:
            PermissionService._bump_epoch(
                PermissionService._company_epoch_key(company_id)
            )
        else:
            PermissionService._bump_epoch(PermissionService.GLOBAL_EPOCH_KEY)

    @staticmethod
    def _get_active_roles(user: User, company_id: int | None = None):
        """
        Obtiene los roles activos del usuario considerando el contexto de empresa si se provee.
        FAIL-CLOSED: Si se especifica company_id, SOLO retorna roles de membresías activas
        (status='ACTIVE', is_active=True) en ESA empresa (sin fallback cross-tenant).
        """
        if company_id is not None:
            if not hasattr(user, "memberships"):
                return []
            return [
                m.role
                for m in user.memberships.filter(
                    company_id=company_id,
                    is_active=True,
                    status="ACTIVE",
                    company__is_active=True,
                    role__is_active=True,
                ).select_related("role")
            ]

        # Sin contexto de empresa explícito: roles globales/legados directos (UserRole)
        is_staff = getattr(user, "is_staff", False)
        roles = []
        if hasattr(user, "user_roles"):
            if (
                hasattr(user, "_prefetched_objects_cache")
                and "user_roles" in user._prefetched_objects_cache
            ):
                roles = [
                    ur.role
                    for ur in user.user_roles.all()
                    if ur.role.is_active
                    and (not is_staff or ur.role.company_id is None)
                ]
            else:
                qs = user.user_roles.filter(role__is_active=True)
                if is_staff:
                    qs = qs.filter(role__company__isnull=True)
                roles = [ur.role for ur in qs.select_related("role")]

        # Personal interno SaaS (is_staff) nunca hereda permisos de membresías ERP
        # cuando opera sin contexto de empresa.
        if not roles and not is_staff and hasattr(user, "memberships"):
            roles = [
                m.role
                for m in user.memberships.filter(
                    is_active=True,
                    status="ACTIVE",
                    company__is_active=True,
                    role__is_active=True,
                ).select_related("role")
            ]

        return roles

    @staticmethod
    def get_effective_permissions(
        user: User,
        company_id: int | None = None,
    ) -> dict[str, bool]:
        """
        Calcula los permisos efectivos de un usuario fusionando
        los permisos de todos sus roles activos en el contexto de la empresa.

        La fusión utiliza **unión lógica (OR)**: si *cualquier* rol
        otorga un permiso, el usuario lo tiene.
        """

        cache_key = (
            f"user_permissions_{user.pk}_{company_id}"
            if company_id is not None
            else f"user_permissions_{user.pk}"
        )
        ver_key = f"{cache_key}_ver"
        current_ver = PermissionService._get_cache_version_tuple(company_id)

        cached_permissions = cache.get(cache_key)
        cached_ver = cache.get(ver_key)

        if cached_permissions is not None and cached_ver == current_ver:
            return cached_permissions

        timeout = getattr(settings, "CACHE_TIMEOUTS", {}).get("permissions", 600)

        from apps.saas_admin.constants import SAAS_PERMISSION_CODES

        if user.is_superuser:
            val = {code: True for code in SecurityRegistry.get_all_security_codes()}
            if company_id is None:
                for scode in SAAS_PERMISSION_CODES:
                    val[scode] = True
            cache.set(cache_key, val, timeout=timeout)
            cache.set(ver_key, current_ver, timeout=timeout)
            return val

        all_codes = SecurityRegistry.get_all_security_codes()
        effective: dict[str, bool] = {code: False for code in all_codes}

        active_roles = PermissionService._get_active_roles(user, company_id=company_id)

        for role in active_roles:
            for code in all_codes:
                if PermissionService.role_grants_permission(role, code):
                    effective[code] = True

        # Evaluar permisos administrativos SaaS únicamente fuera de contexto tenant
        # y estrictamente sobre roles globales de sistema (company=None) para staff interno.
        if company_id is None and getattr(user, "is_staff", False):
            global_roles = [
                r for r in active_roles if getattr(r, "company_id", None) is None
            ]
            for scode in SAAS_PERMISSION_CODES:
                effective[scode] = any(
                    PermissionService.role_grants_permission(role, scode)
                    for role in global_roles
                )

        # Filtrar por módulos contratados por la empresa (Entitlements)
        if company_id is not None:
            from apps.company_info.models import CompanyInfo
            from apps.subscriptions.services.company_entitlement_service import (
                CompanyEntitlementService,
            )

            company = CompanyInfo.objects.filter(pk=company_id).first()
            if company:
                effective = CompanyEntitlementService.filter_effective_permissions(
                    company, effective
                )

        cache.set(cache_key, effective, timeout=timeout)
        cache.set(ver_key, current_ver, timeout=timeout)
        return effective

    @staticmethod
    def resolve_permission(
        permissions: dict | None,
        permission_code: str,
    ) -> bool:
        """
        Evalúa un permiso en el JSON del rol.

        Soporta formato plano (``{"users.view": true}``) y jerárquico
        (``{"users": {"view": true}}``).
        """

        if not permissions or not isinstance(permissions, dict):
            return False

        if permission_code in permissions:
            return permissions[permission_code] is True

        parts = permission_code.split(".")
        current: object = permissions

        for part in parts:
            if not isinstance(current, dict) or part not in current:
                return False
            current = current[part]

        return current is True

    @staticmethod
    def role_grants_permission(
        role: Role,
        permission_code: str,
    ) -> bool:
        """Indica si un rol concede un código de permiso (JSON dinámico)."""

        return PermissionService.resolve_permission(
            role.permissions,
            permission_code,
        )

    @staticmethod
    def user_has_permission(
        user: User,
        permission_code: str,
        company_id: int | None = None,
    ) -> bool:
        """
        Verifica si un usuario posee un permiso específico (opcionalmente dentro del contexto de una empresa).
        """

        if getattr(user, "is_superuser", False):
            return True

        if company_id is not None:
            effective = PermissionService.get_effective_permissions(
                user, company_id=company_id
            )
        else:
            effective = PermissionService.get_effective_permissions(user)
        return effective.get(permission_code, False)

    @staticmethod
    def get_navigation(
        effective_permissions: dict[str, bool],
    ) -> list[dict]:
        """
        Genera la estructura de navegación filtrada según
        los permisos efectivos del usuario.

        Delega a ``NavigationBuilder`` como fachada (Facade).
        """

        from apps.core.security.builders.navigation_builder import NavigationBuilder

        return NavigationBuilder.build(effective_permissions)

    @staticmethod
    def get_user_role_names(user: User, company_id: int | None = None) -> list[str]:
        """Devuelve los nombres de los roles activos del usuario en la empresa."""

        active_roles = PermissionService._get_active_roles(user, company_id=company_id)
        return [role.role_name for role in active_roles]

    @staticmethod
    def has_any_active_role(user: User, company_id: int | None = None) -> bool:
        """Verifica que el usuario tiene al menos un rol activo asignado."""

        if getattr(user, "is_superuser", False):
            return True

        active_roles = PermissionService._get_active_roles(user, company_id=company_id)
        return len(active_roles) > 0

    @staticmethod
    def has_any_permission(
        effective_permissions: dict[str, bool],
    ) -> bool:
        """Verifica que el usuario posee al menos un permiso efectivo."""

        return any(effective_permissions.values())

    @staticmethod
    def has_any_saas_permission(user: User) -> bool:
        """Verifica que el usuario interno posee al menos un permiso saas.* efectivo."""

        if not user or not getattr(user, "is_active", False):
            return False
        if getattr(user, "is_superuser", False):
            return True
        if not getattr(user, "is_staff", False):
            return False

        effective = PermissionService.get_effective_permissions(user, company_id=None)
        return any(
            granted and code.startswith("saas.") for code, granted in effective.items()
        )

from typing import Optional

from django.contrib.auth import get_user_model
from django.db.models import Q, QuerySet

from apps.core.security.services.permission_service import PermissionService
from apps.saas_admin.constants import (
    PROFILE_ROLE_MAPPING,
    SAAS_PERMISSION_CATALOG,
    resolve_profile_from_role_name,
)

User = get_user_model()


class SaaSTeamSelector:
    """
    Selector centralizado para consultas de lectura sobre el personal y equipo interno del SaaS.
    Filtra estrictamente a usuarios internos (is_staff=True o is_superuser=True),
    garantizando aislamiento de usuarios empresariales de clientes.
    """

    @classmethod
    def get_team_members(
        cls,
        search: Optional[str] = None,
        saas_profile: Optional[str] = None,
        is_active: Optional[bool] = None,
    ) -> QuerySet[User]:
        """
        Retorna el QuerySet optimizado de los miembros del equipo interno SaaS.
        """
        qs = (
            User.objects.filter(Q(is_staff=True) | Q(is_superuser=True))
            .prefetch_related("user_roles__role")
            .order_by("-is_superuser", "id_user")
        )

        if search:
            term = search.strip()
            qs = qs.filter(
                Q(username__icontains=term)
                | Q(first_name__icontains=term)
                | Q(last_name__icontains=term)
                | Q(email__icontains=term)
                | Q(document_number__icontains=term)
            )

        if is_active is not None:
            qs = qs.filter(is_active=is_active)

        if saas_profile:
            prof = saas_profile.strip().upper()
            if prof == "SUPERADMIN":
                qs = qs.filter(is_superuser=True)
            elif prof == "SUPPORT":
                qs = qs.filter(user_roles__role__role_name__icontains="Soporte")
            elif prof == "SALES":
                qs = qs.filter(user_roles__role__role_name__icontains="Ventas")
            elif prof == "FINANCE":
                qs = qs.filter(user_roles__role__role_name__icontains="Finanzas")

        return qs.distinct()

    @classmethod
    def get_team_member_by_id(cls, user_id: int) -> Optional[User]:
        """
        Retorna un miembro específico del equipo SaaS o None si no existe o no es staff/superuser.
        """
        return (
            User.objects.filter(pk=user_id)
            .filter(Q(is_staff=True) | Q(is_superuser=True))
            .prefetch_related("user_roles__role")
            .first()
        )

    @classmethod
    def get_available_roles(cls) -> list[dict]:
        """
        Retorna el catálogo canónico de perfiles funcionales definidos para el equipo interno.
        """
        return [
            {
                "code": code,
                "label": cfg["label"],
                "description": cfg["description"],
                "permissions": list(cfg["permissions"].keys()),
            }
            for code, cfg in PROFILE_ROLE_MAPPING.items()
        ]

    @classmethod
    def get_self_profile_context(cls, user: User) -> dict:
        """
        Retorna la identidad administrativa SaaS y los permisos efectivos del usuario actual.
        """
        profile = "SUPERADMIN" if user.is_superuser else "STAFF"
        role_display = (
            "Propietario / Superadministrador"
            if user.is_superuser
            else "Personal Interno"
        )

        if not user.is_superuser:
            ur = (
                user.user_roles.filter(role__company__isnull=True, role__is_active=True)
                .select_related("role")
                .first()
            )
            if ur and ur.role:
                role_display = ur.role.role_name
                profile = resolve_profile_from_role_name(ur.role.role_name)

        effective = PermissionService.get_effective_permissions(user, company_id=None)
        saas_perms = {
            code: bool(granted)
            for code, granted in effective.items()
            if code.startswith("saas.")
        }

        return {
            "id_user": user.id_user,
            "username": user.username,
            "email": user.email,
            "full_name": user.get_full_name() or user.username,
            "is_staff": bool(user.is_staff),
            "is_superuser": bool(user.is_superuser),
            "saas_profile": profile,
            "role_display": role_display,
            "permissions": saas_perms,
            "permission_catalog": list(SAAS_PERMISSION_CATALOG),
        }

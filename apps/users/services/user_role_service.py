from django.core.exceptions import ValidationError
from django.db import transaction

from apps.core.exceptions.custom_exceptions import (
    RoleInactiveException,
    UserInactiveException,
    UserRoleAlreadyExistsException,
)
from apps.core.security.services.permission_service import PermissionService
from apps.core.services.base_service import BaseService
from apps.users.models import UserRole


class UserRoleService(BaseService[UserRole]):
    """
    Servicio encargado de la lógica de negocio relacionada
    con la asignación de roles a usuarios.
    """

    def __init__(self):
        super().__init__(UserRole)

    def validate(self, data: dict, instance=None) -> dict:
        company_id = data.pop("company_id", None)
        user = data.get("user")
        role = data.get("role")

        # Validar que el rol esté activo
        target_role = role if role else (instance.role if instance else None)
        if target_role and not target_role.is_active:
            raise RoleInactiveException()

        # Validar que el usuario esté activo
        target_user = user if user else (instance.user if instance else None)
        if target_user and not target_user.is_active:
            raise UserInactiveException()

        if company_id is not None:
            if target_role and target_role.company_id not in (None, company_id):
                raise ValidationError(
                    {"role": "El rol no pertenece a la empresa activa."}
                )
            if (
                target_user
                and not target_user.memberships.filter(
                    company_id=company_id,
                    is_active=True,
                    status="ACTIVE",
                ).exists()
            ):
                raise ValidationError(
                    {"user": "El usuario no pertenece a la empresa activa."}
                )

        if instance is None:
            if user and role:
                existing = UserRole.all_objects.filter(user=user, role=role).first()
                if existing:
                    if existing.deleted_at is None:
                        raise UserRoleAlreadyExistsException()
                    else:
                        data["_existing_assignment"] = existing
        else:
            current_user = user if user else instance.user
            current_role = role if role else instance.role

            exists = (
                UserRole.objects.filter(
                    user=current_user,
                    role=current_role,
                )
                .exclude(
                    pk=instance.pk,
                )
                .exists()
            )

            if exists:
                raise UserRoleAlreadyExistsException()

        return data

    def perform_create(self, data: dict) -> UserRole:
        existing = data.pop("_existing_assignment", None)
        if existing:
            existing.restore()
            return existing

        user_role = UserRole(**data)
        user_role.full_clean()
        user_role.save()
        return user_role

    def perform_update(self, instance: UserRole, data: dict) -> UserRole:
        for field, value in data.items():
            setattr(
                instance,
                field,
                value,
            )
        instance.full_clean()
        instance.save()
        return instance

    @staticmethod
    def _invalidate_permissions(user_role: UserRole) -> None:
        PermissionService.invalidate_user_cache(
            user_id=user_role.user_id,
            company_id=getattr(user_role.role, "company_id", None),
        )

    @staticmethod
    @transaction.atomic
    def create_user_role(
        validated_data: dict,
        company_id: int | None = None,
    ) -> UserRole:
        """
        Asigna un rol a un usuario.
        """
        payload = dict(validated_data)
        if company_id is not None:
            payload["company_id"] = company_id
        user_role = UserRoleService().create(**payload)
        UserRoleService._invalidate_permissions(user_role)
        return user_role

    @staticmethod
    @transaction.atomic
    def update_user_role(
        user_role: UserRole,
        validated_data: dict,
        company_id: int | None = None,
    ) -> UserRole:
        """
        Actualiza una asignación de rol.
        """
        payload = dict(validated_data)
        if company_id is not None:
            payload["company_id"] = company_id
        user_role = UserRoleService().update(user_role, **payload)
        UserRoleService._invalidate_permissions(user_role)
        return user_role

    @staticmethod
    @transaction.atomic
    def deactivate_user_role(
        user_role: UserRole,
    ) -> UserRole:
        """
        Desactiva una asignación.
        """
        UserRoleService().delete(user_role)
        UserRoleService._invalidate_permissions(user_role)
        return user_role

    @staticmethod
    @transaction.atomic
    def restore_user_role(
        user_role: UserRole,
    ) -> UserRole:
        """
        Restaura una asignación.
        """
        user_role.restore()
        UserRoleService._invalidate_permissions(user_role)
        return user_role

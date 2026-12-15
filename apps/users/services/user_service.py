import logging

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q

from apps.core.exceptions.custom_exceptions import (
    DocumentAlreadyExistsException,
    EmailAlreadyExistsException,
    UserAlreadyExistsException,
    UserInactiveException,
)
from apps.core.services.base_service import BaseService
from apps.users.models import CompanyMembership, Role, User, UserRole

logger = logging.getLogger(__name__)


class UserService(BaseService[User]):
    """
    Servicio encargado de la lógica de negocio relacionada con los usuarios.
    """

    def __init__(self):
        super().__init__(User)

    def validate(self, data: dict, instance=None) -> dict:
        username = data.get("username")
        email = data.get("email")
        document_number = data.get("document_number")

        user_mgr = getattr(User, "all_objects", User.objects)

        if instance is None:
            if username and user_mgr.filter(username=username).exists():
                raise UserAlreadyExistsException()

            if email and user_mgr.filter(email=email).exists():
                raise EmailAlreadyExistsException()

            if (
                document_number
                and user_mgr.filter(document_number=document_number).exists()
            ):
                raise DocumentAlreadyExistsException()
        else:
            if (
                username
                and user_mgr.filter(username=username).exclude(pk=instance.pk).exists()
            ):
                raise UserAlreadyExistsException()

            if email and user_mgr.filter(email=email).exclude(pk=instance.pk).exists():
                raise EmailAlreadyExistsException()

            if (
                document_number
                and user_mgr.filter(document_number=document_number)
                .exclude(pk=instance.pk)
                .exists()
            ):
                raise DocumentAlreadyExistsException()

        return data

    def perform_create(self, data: dict) -> User:
        company_id = data.pop("company_id", None)
        password = data.pop("password")
        roles_ids = data.pop("roles", [])

        if not company_id:
            from apps.core.context import get_current_company_id

            company_id = get_current_company_id()

        if company_id:
            from apps.subscriptions.services.company_entitlement_service import (
                CompanyEntitlementService,
            )

            CompanyEntitlementService.enforce_quota(company_id, "users")

        if "email" in data and data["email"]:
            data["email"] = data["email"].strip().lower()
        user = User(**data)
        user.set_password(password)
        user.full_clean()
        user.save()

        if company_id:
            allowed_roles_qs = Role.objects.filter(
                Q(company_id=company_id) | Q(company__isnull=True),
                is_active=True,
            )
            if roles_ids:
                role = allowed_roles_qs.filter(id_role__in=roles_ids).first()
                if not role:
                    raise ValidationError(
                        {
                            "roles": (
                                "El rol especificado no existe o no pertenece "
                                "a la empresa activa."
                            )
                        }
                    )
            else:
                role = allowed_roles_qs.order_by("id_role").first()
                if not role:
                    raise ValidationError(
                        {
                            "roles": (
                                "No existe un rol activo disponible para crear "
                                "la membresía empresarial."
                            )
                        }
                    )

            CompanyMembership.objects.create(
                user=user,
                company_id=company_id,
                role=role,
                status=CompanyMembership.MembershipStatus.ACTIVE,
                is_owner=False,
            )
            from apps.core.security.services.permission_service import PermissionService

            PermissionService.invalidate_user_cache(user.pk, company_id=company_id)
        elif roles_ids:
            from apps.users.services.user_role_service import UserRoleService

            roles = Role.objects.filter(
                id_role__in=roles_ids,
                company__isnull=True,
                is_active=True,
            )
            for role in roles:
                UserRoleService.create_user_role({"user": user, "role": role})

        if company_id:
            try:
                from apps.notifications.services import NotificationService

                NotificationService().notify_user_created(
                    username=user.username,
                    company_id=company_id,
                    origin_id=str(user.pk),
                )
            except Exception:
                logger.warning(
                    "No se pudo enviar notificación de usuario creado '%s' en empresa %s.",
                    user.username,
                    company_id,
                    exc_info=True,
                )

        return user

    def perform_update(self, instance: User, data: dict) -> User:
        company_id = data.pop("company_id", None)
        password = data.pop("password", None)
        roles_ids = data.pop("roles", None)

        if not company_id:
            from apps.core.context import get_current_company_id

            company_id = get_current_company_id()

        if "email" in data and data["email"]:
            data["email"] = data["email"].strip().lower()

        for field, value in data.items():
            setattr(instance, field, value)

        if password:
            instance.set_password(password)

        instance.full_clean()
        instance.save()

        if roles_ids is not None:
            if company_id:
                allowed_roles_qs = Role.objects.filter(
                    Q(company_id=company_id) | Q(company__isnull=True),
                    is_active=True,
                )
                membership = CompanyMembership.objects.filter(
                    user=instance, company_id=company_id
                ).first()

                if membership:
                    if roles_ids:
                        role = allowed_roles_qs.filter(id_role__in=roles_ids).first()
                        if not role:
                            raise ValidationError(
                                {
                                    "roles": (
                                        "El rol especificado no existe o no pertenece "
                                        "a la empresa activa."
                                    )
                                }
                            )
                        membership.role = role
                        membership.status = CompanyMembership.MembershipStatus.ACTIVE
                        membership.is_active = True
                        membership.save()
                    else:
                        membership.status = CompanyMembership.MembershipStatus.SUSPENDED
                        membership.is_active = False
                        membership.save()
                elif roles_ids:
                    role = allowed_roles_qs.filter(id_role__in=roles_ids).first()
                    if not role:
                        raise ValidationError(
                            {
                                "roles": (
                                    "El rol especificado no existe o no pertenece "
                                    "a la empresa activa."
                                )
                            }
                        )
                    CompanyMembership.objects.create(
                        user=instance,
                        company_id=company_id,
                        role=role,
                        status=CompanyMembership.MembershipStatus.ACTIVE,
                    )
            else:
                from apps.users.services.user_role_service import UserRoleService

                for ur in UserRole.objects.filter(user=instance):
                    ur.delete()

                if roles_ids:
                    roles = Role.objects.filter(
                        id_role__in=roles_ids,
                        company__isnull=True,
                        is_active=True,
                    )
                    for role in roles:
                        UserRoleService.create_user_role(
                            {"user": instance, "role": role}
                        )

            from apps.core.security.services.permission_service import PermissionService

            if company_id:
                PermissionService.invalidate_user_cache(
                    instance.pk, company_id=company_id
                )
            else:
                PermissionService.invalidate_user_cache(instance.pk)

        return instance

    def perform_delete(self, instance: User, soft_delete: bool = True) -> None:
        if not instance.is_active:
            raise UserInactiveException()

        if soft_delete:
            instance.delete()
        else:
            if hasattr(instance, "hard_delete"):
                instance.hard_delete()
            else:
                instance.delete()

        from apps.core.security.services.permission_service import PermissionService

        PermissionService.invalidate_user_cache(instance.pk)

    @staticmethod
    @transaction.atomic
    def create_user(company_id: int | None, validated_data: dict) -> User:
        """
        Crea un nuevo usuario aplicando las reglas de negocio.
        """
        return UserService().create(company_id=company_id, **validated_data)

    @staticmethod
    @transaction.atomic
    def update_user(user: User, company_id: int, validated_data: dict) -> User:
        """
        Actualiza un usuario aplicando las reglas de negocio.
        """
        return UserService().update(user, company_id=company_id, **validated_data)

    @staticmethod
    @transaction.atomic
    def deactivate_user(user: User) -> User:
        """
        Realiza el borrado lógico de un usuario.

        No elimina el registro físicamente de la base de datos.
        Cambia el estado del usuario a inactivo y registra la fecha de borrado.
        """
        UserService().delete(user, soft_delete=True)
        return user

    @staticmethod
    @transaction.atomic
    def restore_user(user: User) -> User:
        """
        Reactiva un usuario previamente desactivado.
        """
        restored = UserService().restore(user)
        from apps.core.security.services.permission_service import PermissionService

        PermissionService.invalidate_user_cache(user.pk)
        return restored

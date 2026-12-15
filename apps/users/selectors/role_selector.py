from django.db.models import Q
from django.shortcuts import get_object_or_404

from apps.core.selectors.base_selector import BaseSelector
from apps.users.models import Role


class RoleSelector(BaseSelector[Role]):
    """
    Selector encargado de las consultas relacionadas con los roles.

    Los Selectors unicamente contienen logica de lectura.
    No deben crear, actualizar ni eliminar registros.
    """

    def __init__(self):
        super().__init__(Role)

    @staticmethod
    def get_roles(company_id: int | None = None):
        """
        Retorna todos los roles ordenados por nombre.
        """
        qs = Role.objects.all()
        if company_id:
            return qs.filter(Q(company_id=company_id) | Q(company_id__isnull=True))
        return qs.filter(company__isnull=True)

    @staticmethod
    def get_active_roles():
        """
        Retorna únicamente los roles activos.
        """
        return RoleSelector().get_active().order_by("role_name")

    @staticmethod
    def get_role_by_id(
        id_role: int,
        include_deleted: bool = False,
        company_id: int | None = None,
        include_global: bool = True,
        allow_all: bool = False,
    ) -> Role:
        """
        Obtiene un rol por su identificador respetando el aislamiento multiempresa.

        Lanza un 404 si no existe o pertenece a otra empresa.
        """
        qs = RoleSelector().get_queryset(include_deleted=include_deleted)
        if company_id is not None:
            if include_global:
                qs = qs.filter(Q(company_id=company_id) | Q(company_id__isnull=True))
            else:
                qs = qs.filter(company_id=company_id)
        elif not allow_all:
            qs = qs.filter(company__isnull=True)

        return get_object_or_404(
            qs,
            id_role=id_role,
        )

    @staticmethod
    def role_exists(role_name: str) -> bool:
        """
        Verifica si ya existe un rol con el mismo nombre.
        """
        return RoleSelector().exists(role_name__iexact=role_name)

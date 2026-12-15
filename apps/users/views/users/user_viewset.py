from django.core.exceptions import ValidationError
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.filters import OrderingFilter, SearchFilter

from apps.core.security import HasPermission
from apps.core.security.services.permission_service import PermissionService
from apps.core.views.base_viewset import BaseViewSet
from apps.users.docs.user_docs import (
    user_create_schema,
    user_delete_schema,
    user_detail_schema,
    user_list_schema,
    user_partial_update_schema,
    user_restore_schema,
    user_update_schema,
)
from apps.users.models import User
from apps.users.permissions import IsAuthenticatedAndActive
from apps.users.selectors.user_selector import UserSelector
from apps.users.serializers.user_serializer import (
    UserCreateSerializer,
    UserDetailSerializer,
    UserListSerializer,
    UserUpdateSerializer,
)
from apps.users.services.user_service import UserService


class UserViewSet(BaseViewSet):
    """
    ViewSet encargado de administrar los usuarios del sistema.

    Responsabilidades:
    -Listar usuarios.
    -Obtener un usuario.
    -Crear usuarios.
    -Actualizar usuarios.
    -Eliminar usuarios.
    """

    queryset = User.objects.all()

    serializer_class = UserDetailSerializer

    permission_classes = [
        IsAuthenticatedAndActive,
    ]

    filter_backends = [SearchFilter, OrderingFilter]

    search_fields = [
        "username",
        "first_name",
        "last_name",
        "email",
        "document_number",
    ]

    ordering_fields = [
        "id_user",
        "username",
        "first_name",
        "last_name",
        "email",
        "is_active",
    ]

    ordering = ["id_user"]

    def get_queryset(self):
        """
        Obtiene el queryset de usuarios desde la capa
        de Selectors aislado por tenant.
        """
        company_id = self.get_company_id(self.request)
        qs = UserSelector.get_users(company_id=company_id)
        return self.isolate_queryset(qs)

    def get_serializer_class(self):
        """
        Retorna el serializer correspondiente segun la accion
        ejecutada por el ViewSet
        """

        serializer_classes = {
            "list": UserListSerializer,
            "retrieve": UserDetailSerializer,
            "create": UserCreateSerializer,
            "update": UserUpdateSerializer,
            "partial_update": UserUpdateSerializer,
        }

        return serializer_classes.get(
            self.action,
            UserDetailSerializer,
        )

    def get_permissions(self):
        """
        Retorna los permisos correspondiente segun
        la accion ejecutada
        """

        permission_classes = {
            "list": (
                IsAuthenticatedAndActive,
                HasPermission("users.view"),
            ),
            "retrieve": (
                IsAuthenticatedAndActive,
                HasPermission("users.view"),
            ),
            "create": (
                IsAuthenticatedAndActive,
                HasPermission("users.create"),
            ),
            "update": (
                IsAuthenticatedAndActive,
                HasPermission("users.update"),
            ),
            "partial_update": (
                IsAuthenticatedAndActive,
                HasPermission("users.update"),
            ),
            "destroy": (
                IsAuthenticatedAndActive,
                HasPermission("users.delete"),
            ),
            "restore": (
                IsAuthenticatedAndActive,
                HasPermission("users.update"),
            ),
        }

        permissions = permission_classes.get(
            self.action,
            (IsAuthenticatedAndActive,),
        )

        return [permission() for permission in permissions]

    @user_list_schema
    def list(self, request, *args, **kwargs):
        """
        Lista todos los usuarios del sistema.
        """
        queryset = self.filter_queryset(self.get_queryset())

        page = self.paginate_queryset(queryset)

        if page is not None:
            serializer = self.get_serializer(page, many=True)

            return self.get_paginated_response(serializer.data)

        serializer = self.get_serializer(
            queryset,
            many=True,
        )

        return self.success_response(
            data=serializer.data,
            code="USERS_FETCHED",
            message="Usuarios obtenidos correctamente.",
        )

    @user_detail_schema
    def retrieve(self, request, *args, **kwargs):
        """
        Obtiene el detalle de un usuario.
        """

        user = self.get_object()

        serializer = self.get_serializer(user)

        return self.success_response(
            data=serializer.data,
            code="USER_FETCHED",
            message="Usuarios obtenidos correctamente.",
        )

    @user_create_schema
    def create(self, request, *args, **kwargs):
        """
        Crea un nuevo usuario.
        """

        company_id = self.get_company_id(request)
        if "roles" in request.data:
            if not PermissionService.user_has_permission(
                request.user, "user_roles.create", company_id=company_id
            ):
                raise PermissionDenied(
                    detail="No tiene permisos para asignar roles.",
                    code="PERMISSION_DENIED",
                )

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        if not company_id:
            return self.error_response(
                message="Se requiere una empresa activa para crear usuarios.",
                code="COMPANY_REQUIRED",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        user = UserService.create_user(
            company_id=company_id, validated_data=serializer.validated_data
        )

        response_serializer = UserDetailSerializer(user)

        return self.success_response(
            data=response_serializer.data,
            code="USER_CREATED",
            message="Usuario creado correctamente.",
            status_code=status.HTTP_201_CREATED,
        )

    @user_update_schema
    def update(self, request, *args, **kwargs):
        """
        Actualiza completamente un usuario.
        """

        company_id = self.get_company_id(request)
        if "roles" in request.data:
            if not PermissionService.user_has_permission(
                request.user, "user_roles.update", company_id=company_id
            ):
                raise PermissionDenied(
                    detail="No tiene permisos para actualizar roles.",
                    code="PERMISSION_DENIED",
                )

        user = self.get_object()

        serializer = self.get_serializer(
            user,
            data=request.data,
        )
        serializer.is_valid(raise_exception=True)

        update_user = UserService.update_user(
            user=user,
            company_id=company_id,
            validated_data=serializer.validated_data,
        )

        response_serializer = UserDetailSerializer(update_user)

        return self.success_response(
            data=response_serializer.data,
            code="USER_UPDATED",
            message="Usuario actualizado correctamente",
        )

    @user_partial_update_schema
    def partial_update(self, request, *args, **kwargs):
        """
        Actualizar parcialmente un usuario.
        """

        company_id = self.get_company_id(request)
        if "roles" in request.data:
            if not PermissionService.user_has_permission(
                request.user, "user_roles.update", company_id=company_id
            ):
                raise PermissionDenied(
                    detail="No tiene permisos para actualizar roles.",
                    code="PERMISSION_DENIED",
                )

        user = self.get_object()

        serializer = self.get_serializer(
            user,
            data=request.data,
            partial=True,
        )
        serializer.is_valid(raise_exception=True)

        update_user = UserService.update_user(
            user=user,
            company_id=company_id,
            validated_data=serializer.validated_data,
        )

        response_serializer = UserDetailSerializer(update_user)

        return self.success_response(
            data=response_serializer.data,
            code="USER_PARTIAL_UPDATED",
            message="Usuario actualizado correctamente.",
        )

    @user_delete_schema
    def destroy(self, request, *args, **kwargs):
        """
        Realiza el borrado logico de un usuario.
        """

        user = self.get_object()
        UserService.deactivate_user(user)

        return self.success_response(
            code="USER_DELETED",
            message="Usuario desactivado correctamente.",
            data=None,
        )

    @user_restore_schema
    @action(
        detail=True,
        methods=["post"],
        url_path="restore",
    )
    def restore(self, request, pk=None):
        """
        Restaura un usuario previamente desactivado.
        """

        company_id = self.get_company_id(request)
        if company_id is None and not getattr(request.user, "is_superuser", False):
            raise PermissionDenied(
                detail="Se requiere una empresa activa para restaurar usuarios.",
                code="COMPANY_REQUIRED",
            )
        user = UserSelector.get_by_id(
            pk,
            include_deleted=True,
            company_id=company_id,
        )

        try:
            UserService.restore_user(user)

            serializer = UserDetailSerializer(user)

            return self.success_response(
                message="Usuario restaurado correctamente.",
                code="USER_RESTORED",
                data=serializer.data,
                status_code=status.HTTP_200_OK,
            )

        except ValidationError as exception:
            return self.handle_validation_error(
                exception,
                message="No fue posible restaurar el usuario.",
            )

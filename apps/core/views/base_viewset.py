from django.core.exceptions import ValidationError
from rest_framework import status
from rest_framework.exceptions import PermissionDenied
from rest_framework.viewsets import GenericViewSet, ModelViewSet, ReadOnlyModelViewSet

from apps.core.tenant import (
    apply_tenant_filter,
    get_user_active_company_ids,
    has_direct_company_field,
    is_tenant_model,
    resolve_authorized_company_id,
)
from apps.core.utils.api_response import ApiResponse


class BaseResponseMixin:
    """
    Mixin con helpers de respuestas estandarizadas e idempotencia HTTP transversal.
    """

    auto_idempotent_methods: tuple[str, ...] = ()
    idempotency_exempt_actions: tuple[str, ...] = (
        "preview",
        "preview_draft",
        "metadata",
    )

    def _get_default_idempotency_scope(self, request) -> str:
        action_name = (
            getattr(self, "action", None) or getattr(request, "method", "POST").lower()
        )
        return f"http.{self.__class__.__name__.lower()}.{action_name}"

    def initial(self, request, *args, **kwargs):
        """
        Ejecuta inicialización DRF (auth/permisos/throttle) y aplica protección
        automática con Idempotency-Key en mutaciones HTTP cuando el cliente
        envía el encabezado.
        """
        super().initial(request, *args, **kwargs)
        if not self.auto_idempotent_methods:
            return

        method = (getattr(request, "method", "") or "").upper()
        if method not in self.auto_idempotent_methods:
            return

        action_name = getattr(self, "action", None)
        if action_name in self.idempotency_exempt_actions:
            return

        from apps.core.services.idempotency_service import IdempotencyService

        if IdempotencyService.extract_key(request) is None:
            return

        if getattr(request, "_idempotency_wrapped", False) or getattr(
            request, "_idempotency_active", False
        ):
            return

        method_attr = method.lower()
        orig_handler = getattr(self, method_attr, None)
        if orig_handler is None:
            return

        scope = self._get_default_idempotency_scope(request)

        def _idempotent_http_handler(req, *h_args, **h_kwargs):
            req._idempotency_wrapped = True
            return IdempotencyService.execute(
                request=req,
                scope=scope,
                company_id=self.get_company_id(req),
                handler=lambda: orig_handler(req, *h_args, **h_kwargs),
                required=False,
            )

        setattr(self, method_attr, _idempotent_http_handler)

    def get_company_id(self, request=None) -> int | None:
        """
        Resuelve y autoriza de forma segura el ID de la empresa activa de la petición.
        Nunca acepta un ?company_id= no autorizado ni permite suplantación multi-tenant.
        """
        req = request or getattr(self, "request", None)
        return resolve_authorized_company_id(req)

    @staticmethod
    def success_response(
        *,
        data=None,
        code="SUCCESS",
        message="Operacion realizada correctamente.",
        status_code=status.HTTP_200_OK,
    ):
        """
        Retorna una respuesta exitosa estandarizada.
        """
        return ApiResponse.success(
            data=data,
            code=code,
            message=message,
            status_code=status_code,
        )

    @staticmethod
    def error_response(
        *,
        message="Ha ocurrido un error.",
        code="ERROR",
        errors=None,
        status_code=status.HTTP_400_BAD_REQUEST,
    ):
        """
        Retorna una respuesta de error estandarizada.
        """
        return ApiResponse.error(
            message=message,
            code=code,
            errors=errors,
            status_code=status_code,
        )

    @staticmethod
    def handler_validation_error(
        exception: ValidationError,
        message="Error de validacion.",
    ):
        """
        Convierte un ValidationError de Django en una respuesta
        uniforme para toda la API.
        """
        errors = (
            exception.message_dict
            if hasattr(exception, "message_dict")
            else exception.messages
        )
        return ApiResponse.error(
            message=message,
            errors=errors,
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    handle_validation_error = handler_validation_error

    def run_idempotent(
        self,
        request,
        scope: str,
        handler,
        *,
        required: bool = False,
    ):
        """
        Ejecuta un handler protegido contra duplicación mediante Idempotency-Key
        cuando el cliente envía dicho encabezado, aislado estrictamente al tenant.
        Las operaciones críticas pueden exigir el encabezado.
        """
        if getattr(request, "_idempotency_active", False):
            return handler()

        from apps.core.services.idempotency_service import IdempotencyService

        return IdempotencyService.execute(
            request=request,
            scope=scope,
            company_id=self.get_company_id(request),
            handler=handler,
            required=required,
        )


class TenantIsolationMixin:
    """
    Mixin central que aplica aislamiento estricto multi-tenant a cualquier ViewSet.
    Garantiza que ninguna consulta exponga datos de otras empresas (prevención de IDOR).
    """

    def _apply_tenant_filter(self, qs, company_id=None, company_ids=None):
        return apply_tenant_filter(qs, company_id=company_id, company_ids=company_ids)

    def isolate_queryset(self, qs):
        """
        Aplica aislamiento multi-tenant estricto (Fail-Closed) a un queryset.
        """
        if qs is None:
            return qs

        request = getattr(self, "request", None)
        if not request:
            return qs

        user = getattr(request, "user", None)
        if not user or not getattr(user, "is_authenticated", False):
            model = getattr(qs, "model", None)
            return qs.none() if is_tenant_model(model) else qs

        company_id = (
            self.get_company_id(request) if hasattr(self, "get_company_id") else None
        )
        is_superuser = bool(getattr(user, "is_superuser", False))

        # Superusuario sin X-Company-ID opera de forma global; con X-Company-ID queda aislado a esa empresa
        if is_superuser and not company_id:
            return qs

        # Si tenemos company_id autorizado, filtramos estrictamente por esa empresa
        if company_id is not None:
            return self._apply_tenant_filter(qs, company_id=company_id)

        model = getattr(qs, "model", None)
        user_company_ids = get_user_active_company_ids(user)

        if len(user_company_ids) == 1:
            return self._apply_tenant_filter(qs, company_id=user_company_ids[0])
        elif len(user_company_ids) > 1 and self._is_tenant_model(model):
            raise PermissionDenied(
                "Se requiere especificar la empresa activa mediante el encabezado X-Company-ID al pertenecer a múltiples organizaciones."
            )
        elif user_company_ids:
            return self._apply_tenant_filter(qs, company_ids=user_company_ids)

        # FAIL-CLOSED: Usuario autenticado sin empresas activas no puede listar modelos tenant ajenos
        if self._is_tenant_model(model):
            if model._meta.app_label == "users" and model.__name__ == "User":
                return qs.filter(pk=user.pk)
            return qs.none()

        return qs

    @staticmethod
    def _is_tenant_model(model) -> bool:
        return is_tenant_model(model)

    def get_queryset(self):
        qs = super().get_queryset()
        return self.isolate_queryset(qs)

    def filter_queryset(self, queryset):
        qs = self.isolate_queryset(queryset)
        return super().filter_queryset(qs)


class BaseViewSet(TenantIsolationMixin, BaseResponseMixin, ModelViewSet):
    """
    ViewSet base para todos los módulos de inventario-pme (CRUD completo).
    Incorpora aislamiento multi-tenant automático, inyección de contexto empresarial,
    idempotencia automática por encabezado Idempotency-Key y blindaje contra Mass Assignment e IDOR.
    """

    auto_idempotent_methods = ("POST", "PUT", "PATCH", "DELETE")

    def get_serializer(self, *args, **kwargs):
        """
        Retorna la instancia del serializador asegurando:
        1. Limpieza de campos tenant del payload de entrada (prevención Mass Assignment).
        2. Configuración de 'company' y 'company_id' como read_only.
        3. Inyección automática de company_id en validated_data al validar exitosamente.
        """
        # Sanitizar entrada si el frontend o un atacante envía company o company_id en el cuerpo
        if "data" in kwargs and hasattr(kwargs["data"], "copy"):
            cleaned_data = kwargs["data"].copy()
            if hasattr(cleaned_data, "pop"):
                cleaned_data.pop("company", None)
                cleaned_data.pop("company_id", None)
                kwargs["data"] = cleaned_data

        serializer = super().get_serializer(*args, **kwargs)

        # Blindar campos tenant a nivel de campos del serializador
        if hasattr(serializer, "fields"):
            for fname in ("company", "company_id"):
                if fname in serializer.fields:
                    serializer.fields[fname].read_only = True

        # Inyectar company_id en validated_data para ViewSets que consumen serializer.validated_data
        original_validate = serializer.validate

        def wrapped_validate(attrs):
            validated_attrs = original_validate(attrs)
            company_id = self.get_company_id(self.request)

            model = (
                getattr(serializer.Meta, "model", None)
                if hasattr(serializer, "Meta")
                else None
            )
            if not model and hasattr(self, "queryset") and self.queryset is not None:
                model = getattr(self.queryset, "model", None)

            if self._is_tenant_model(model):
                user = getattr(self.request, "user", None)
                user_has_memberships = (
                    user
                    and getattr(user, "is_authenticated", False)
                    and len(get_user_active_company_ids(user)) > 0
                )
                # Si es una mutación (create/update) y el usuario pertenece a empresas pero no especificó una activa
                if (
                    self.action in ("create", "update", "partial_update")
                    and company_id is None
                    and user_has_memberships
                    and not getattr(user, "is_superuser", False)
                ):
                    raise PermissionDenied(
                        "Se requiere un contexto de empresa activa (encabezado X-Company-ID) para registrar información."
                    )
                if company_id and has_direct_company_field(model):
                    validated_attrs["company_id"] = company_id
            return validated_attrs

        serializer.validate = wrapped_validate
        return serializer

    def perform_create(self, serializer):
        """
        Inyecta automáticamente la empresa activa al persistir nuevos registros multi-tenant.
        Previene la creación de registros huérfanos o con company_id = NULL.
        """
        model = (
            getattr(serializer.Meta, "model", None)
            if hasattr(serializer, "Meta")
            else None
        )
        if not model and hasattr(self, "queryset") and self.queryset is not None:
            model = getattr(self.queryset, "model", None)

        if self._is_tenant_model(model):
            company_id = self.get_company_id(self.request)

            user = getattr(self.request, "user", None)
            user_has_memberships = (
                user
                and getattr(user, "is_authenticated", False)
                and len(get_user_active_company_ids(user)) > 0
            )
            if (
                company_id is None
                and user_has_memberships
                and not getattr(user, "is_superuser", False)
            ):
                raise PermissionDenied(
                    "Se requiere un contexto de empresa activa (encabezado X-Company-ID) para crear este recurso."
                )

            if company_id is not None and has_direct_company_field(model):
                serializer.save(company_id=company_id)
                return

        serializer.save()

    def perform_update(self, serializer):
        """
        Asegura que las actualizaciones mantengan la empresa asignada y bloquea cualquier
        intento de alteración de pertenencia organizacional (blindaje contra IDOR).
        """
        model = (
            getattr(serializer.Meta, "model", None)
            if hasattr(serializer, "Meta")
            else None
        )
        if not model and hasattr(self, "queryset") and self.queryset is not None:
            model = getattr(self.queryset, "model", None)

        if self._is_tenant_model(model) and has_direct_company_field(model):
            instance = serializer.instance
            existing_company_id = getattr(instance, "company_id", None)
            request_company_id = self.get_company_id(self.request)
            company_id = existing_company_id or request_company_id

            user = getattr(self.request, "user", None)
            user_has_memberships = (
                user
                and getattr(user, "is_authenticated", False)
                and len(get_user_active_company_ids(user)) > 0
            )
            if (
                company_id is None
                and user_has_memberships
                and not getattr(user, "is_superuser", False)
            ):
                raise PermissionDenied(
                    "Se requiere un contexto de empresa activa para actualizar este recurso."
                )

            if company_id is not None:
                serializer.save(company_id=company_id)
                return

        serializer.save()


class BaseGenericViewSet(TenantIsolationMixin, BaseResponseMixin, GenericViewSet):
    """
    ViewSet base no opinado para módulos con acciones personalizadas sin CRUD forzado.
    Incorpora aislamiento multi-tenant automático e idempotencia HTTP por encabezado.
    """

    auto_idempotent_methods = ("POST", "PUT", "PATCH", "DELETE")

    def get_serializer(self, *args, **kwargs):
        if "data" in kwargs and hasattr(kwargs["data"], "copy"):
            cleaned_data = kwargs["data"].copy()
            if hasattr(cleaned_data, "pop"):
                cleaned_data.pop("company", None)
                cleaned_data.pop("company_id", None)
                kwargs["data"] = cleaned_data

        serializer = super().get_serializer(*args, **kwargs)

        if hasattr(serializer, "fields"):
            for fname in ("company", "company_id"):
                if fname in serializer.fields:
                    serializer.fields[fname].read_only = True

        return serializer


class BaseReadOnlyViewSet(
    TenantIsolationMixin, BaseResponseMixin, ReadOnlyModelViewSet
):
    """
    ViewSet base para vistas de solo lectura (list y retrieve).
    Incorpora aislamiento multi-tenant estricto y estandarización de respuestas ApiResponse.
    """

    auto_idempotent_methods = ()

import logging
import re

from django.utils.deprecation import MiddlewareMixin

from apps.company_info.models import CompanyInfo
from apps.core.context import reset_current_company_id, set_current_company_id

logger = logging.getLogger(__name__)


class TenantContextMiddleware(MiddlewareMixin):
    """
    Middleware encargado de interceptar el contexto de la Empresa (Tenant).
    Identifica la empresa activa mediante el encabezado HTTP 'X-Company-ID',
    valida la membresía del usuario autenticado y asocia `request.company` y `request.company_id`.
    """

    EXEMPT_PATHS = [
        re.compile(r"^/api/v1/auth/"),
        re.compile(r"^/api/v1/system/"),
        re.compile(r"^/api/v1/saas-admin/"),
        re.compile(r"^/api/v1/versions/"),
        re.compile(r"^/api/v1/company-info/my-companies/"),
        re.compile(r"^/api/v1/companies/my-companies/"),
        re.compile(r"^/api/v1/docs/"),
        re.compile(r"^/api/v1/schema/"),
        re.compile(r"^/api/v1/redoc/"),
        re.compile(r"^/api/docs/"),
        re.compile(r"^/api/schema/"),
        re.compile(r"^/health/"),
        re.compile(r"^/admin/"),
        re.compile(r"^/static/"),
        re.compile(r"^/media/"),
    ]

    def _is_exempt(self, path: str) -> bool:
        return any(pattern.match(path) for pattern in self.EXEMPT_PATHS)

    @staticmethod
    def _error_json(status_code: int, code: str, message: str, detail: str):
        from django.http import JsonResponse

        return JsonResponse(
            {
                "ok": False,
                "success": False,
                "status": status_code,
                "code": code,
                "message": message,
                "data": None,
                "errors": {"company": [detail]},
            },
            status=status_code,
        )

    def process_request(self, request):
        request.company = None
        request.company_id = None
        request.membership = None
        request._tenant_middleware_ran = True
        request._tenant_verified = False

        user = getattr(request, "user", None)
        if not user or not user.is_authenticated:
            # Soporte para pruebas con force_authenticate de DRF
            force_user = getattr(request, "_force_auth_user", None)
            if force_user and force_user.is_authenticated:
                user = force_user
                request.user = user
            force_token = getattr(request, "_force_auth_token", None)
            if force_token is not None:
                payload = getattr(force_token, "payload", None)
                if isinstance(payload, dict):
                    request._jwt_payload = payload

        if not user or not user.is_authenticated:
            # En Django REST Framework, JWT se autentica a menudo dentro de la vista.
            # Decodificamos el token si viene en Authorization Bearer para tener request.user en el middleware.
            auth_header = request.META.get("HTTP_AUTHORIZATION")
            if auth_header and auth_header.startswith("Bearer "):
                try:
                    from rest_framework_simplejwt.authentication import (
                        JWTAuthentication,
                    )

                    jwt_auth = JWTAuthentication()
                    validated_token = jwt_auth.get_validated_token(
                        auth_header.split(" ", 1)[1].strip()
                    )
                    request._jwt_payload = dict(
                        getattr(validated_token, "payload", {}) or {}
                    )
                    user = jwt_auth.get_user(validated_token)
                    request.user = user
                except Exception:
                    user = None

        if not user or not user.is_authenticated:
            request._tenant_token = set_current_company_id(None)
            return None

        jwt_payload = getattr(request, "_jwt_payload", None) or {}
        impersonated_cid = None
        if jwt_payload.get("is_impersonated"):
            raw_imp = jwt_payload.get("impersonated_company") or jwt_payload.get(
                "company_id"
            )
            try:
                impersonated_cid = int(raw_imp)
            except (ValueError, TypeError):
                return self._error_json(
                    403,
                    "TENANT_ACCESS_DENIED",
                    "Token de impersonación con contexto empresarial inválido.",
                    "Claim de empresa impersonada inválido.",
                )

        header_company_id = request.META.get("HTTP_X_COMPANY_ID")
        company_id = None

        if header_company_id is not None and str(header_company_id).strip() != "":
            try:
                company_id = int(str(header_company_id).strip())
                if company_id <= 0:
                    raise ValueError("non-positive company id")
            except (ValueError, TypeError):
                if not self._is_exempt(request.path):
                    return self._error_json(
                        400,
                        "INVALID_COMPANY_CONTEXT",
                        "El encabezado X-Company-ID es inválido.",
                        "Debe proporcionar un identificador numérico positivo válido.",
                    )
                company_id = None

        # Verificar manipulación de ?company_id= en query params (nunca permitido para saltar contexto)
        raw_query_cid = (
            request.GET.get("company_id") if hasattr(request, "GET") else None
        )
        query_cid = None
        if raw_query_cid is not None and str(raw_query_cid).strip() != "":
            try:
                query_cid = int(str(raw_query_cid).strip())
                if query_cid <= 0:
                    raise ValueError("non-positive query company id")
            except (ValueError, TypeError):
                if not self._is_exempt(request.path):
                    return self._error_json(
                        400,
                        "INVALID_COMPANY_CONTEXT",
                        "El parámetro de consulta company_id es inválido.",
                        "Debe ser un identificador numérico positivo.",
                    )

        # Sesión impersonada: confinar estrictamente a impersonated_cid
        if impersonated_cid is not None:
            if (company_id is not None and company_id != impersonated_cid) or (
                query_cid is not None and query_cid != impersonated_cid
            ):
                if not self._is_exempt(request.path):
                    return self._error_json(
                        403,
                        "TENANT_ACCESS_DENIED",
                        "No está permitido cambiar de empresa durante una sesión de impersonación.",
                        "Sesión restringida al inquilino autorizado en el token.",
                    )
            company = (
                CompanyInfo.objects.filter(pk=impersonated_cid, is_active=True)
                .exclude(status=CompanyInfo.CompanyStatus.CANCELLED)
                .first()
            )
            if not company:
                return self._error_json(
                    403,
                    "TENANT_ACCESS_DENIED",
                    "La empresa impersonada no existe o se encuentra inactiva.",
                    "Empresa inactiva o inexistente.",
                )
            request.company = company
            request.company_id = company.pk
            request._tenant_verified = True
            request._tenant_token = set_current_company_id(company.pk)
            return None

        # Si el cliente envía ?company_id= en ruta protegida y no coincide con el header
        if (
            query_cid is not None
            and company_id is not None
            and query_cid != company_id
            and not self._is_exempt(request.path)
        ):
            return self._error_json(
                403,
                "TENANT_ACCESS_DENIED",
                "No está permitido manipular el parámetro company_id.",
                "El parámetro company_id difiere de la empresa activa.",
            )

        from apps.users.models import CompanyMembership

        if company_id is not None:
            if getattr(user, "is_superuser", False):
                company = CompanyInfo.objects.filter(
                    pk=company_id, is_active=True
                ).first()
                if company:
                    request.company = company
                    request.company_id = company.pk
                    request._tenant_verified = True
                    request._tenant_token = set_current_company_id(request.company_id)
                else:
                    if not self._is_exempt(request.path):
                        return self._error_json(
                            403,
                            "TENANT_ACCESS_DENIED",
                            "La empresa solicitada no existe o se encuentra inactiva.",
                            "Empresa inexistente o inactiva.",
                        )
                    request._tenant_token = set_current_company_id(None)
                return None

            membership = (
                CompanyMembership.objects.filter(
                    user=user,
                    company_id=company_id,
                    is_active=True,
                    status=CompanyMembership.MembershipStatus.ACTIVE,
                    company__is_active=True,
                )
                .exclude(company__status=CompanyInfo.CompanyStatus.CANCELLED)
                .select_related("company", "role")
                .first()
            )

            if membership:
                request.company = membership.company
                request.company_id = membership.company_id
                request.membership = membership
                request._tenant_verified = True
                request._tenant_token = set_current_company_id(request.company_id)
                return None

            # Si el usuario solicitó explícitamente un company_id al cual no tiene acceso y la ruta no es exenta:
            if not self._is_exempt(request.path):
                return self._error_json(
                    403,
                    "TENANT_ACCESS_DENIED",
                    "No tiene acceso a la empresa solicitada o su membresía se encuentra inactiva.",
                    "No pertenece a esta organización o membresía inactiva.",
                )

        # Si no envió X-Company-ID, intentamos resolver por empresa única si el usuario tiene exactamente 1
        memberships = (
            CompanyMembership.objects.filter(
                user=user,
                is_active=True,
                status=CompanyMembership.MembershipStatus.ACTIVE,
                company__is_active=True,
            )
            .exclude(company__status=CompanyInfo.CompanyStatus.CANCELLED)
            .select_related("company", "role")
        )

        count = memberships.count()
        if count == 1:
            single = memberships.first()
            if (
                query_cid is not None
                and query_cid != single.company_id
                and not self._is_exempt(request.path)
            ):
                return self._error_json(
                    403,
                    "TENANT_ACCESS_DENIED",
                    "No tiene acceso a la empresa solicitada en el parámetro company_id.",
                    "Parámetro company_id no autorizado.",
                )
            request.company = single.company
            request.company_id = single.company_id
            request.membership = single
            request._tenant_verified = True
        elif query_cid is not None and not self._is_exempt(request.path):
            # Si no envió header X-Company-ID pero intentó inyectar ?company_id=:
            if not getattr(user, "is_superuser", False):
                return self._error_json(
                    403,
                    "TENANT_ACCESS_DENIED",
                    "Debe especificar la empresa activa mediante el encabezado X-Company-ID.",
                    "El parámetro company_id no autoriza el cambio de empresa.",
                )

        if getattr(request, "company_id", None) is not None:
            request._tenant_token = set_current_company_id(request.company_id)
        else:
            request._tenant_verified = True
            request._tenant_token = set_current_company_id(None)

        return None

    def process_response(self, request, response):
        if hasattr(request, "_tenant_token"):
            try:
                reset_current_company_id(request._tenant_token)
            except Exception:
                pass
        return response

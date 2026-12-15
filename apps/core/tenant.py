"""
Resolución centralizada y mapeo canónico de aislamiento Multi-Tenant.

Proporciona una única fuente de verdad (Single Source of Truth) para:
1. Identificar qué modelos pertenecen al ámbito empresarial (directa o indirectamente).
2. Filtrar cualquier QuerySet de manera consistente por company_id (Fail-Closed).
3. Resolver y autorizar la empresa activa de una petición HTTP validando membresías,
   estado de empresa y restricciones de impersonación JWT, bloqueando manipulaciones
   mediante query params (?company_id=) o encabezados no autorizados.
"""

from __future__ import annotations

from typing import Any, Iterable, Optional

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Q, QuerySet
from rest_framework.exceptions import PermissionDenied

# Mapeo canónico (app_label, ModelName) -> ruta ORM hacia CompanyInfo.id_company
INDIRECT_TENANT_RELATION_MAP: dict[tuple[str, str], str] = {
    ("inventory", "Inventory"): "product__company_id",
    ("inventory", "InventoryMovement"): "inventory__product__company_id",
    ("sales", "SaleDetail"): "sale__company_id",
    ("purchases", "PurchaseDetail"): "purchase__company_id",
    ("invoices", "InvoiceItem"): "invoice__company_id",
    ("cash", "CashMovement"): "cash_session__company_id",
    ("finance", "FinancialMovement"): "account__company_id",
    ("finance", "FinancialReconciliation"): "account__company_id",
    ("finance", "FinancialTransfer"): "source_account__company_id",
    ("subscriptions", "SubscriptionPayment"): "subscription__company_id",
    ("users", "CompanyMembership"): "company_id",
}

# Modelos que requieren lógica Q / relación M2M para su aislamiento
SPECIAL_TENANT_MODELS: frozenset[tuple[str, str]] = frozenset(
    {
        ("cash", "Payment"),
        ("users", "User"),
        ("users", "UserRole"),
    }
)


def extract_company_id(company_or_id: Any) -> Optional[int]:
    """Extrae de forma segura un entero positivo de empresa o retorna None."""
    if company_or_id is None or isinstance(company_or_id, bool):
        return None
    raw = (
        getattr(company_or_id, "id_company", None)
        or getattr(company_or_id, "pk", None)
        or company_or_id
    )
    if raw is None or isinstance(raw, bool):
        return None
    try:
        cid = int(str(raw).strip())
        return cid if cid > 0 else None
    except (ValueError, TypeError):
        return None


def parse_header_company_id(raw_value: Any) -> Optional[int]:
    """
    Parsea un valor de encabezado X-Company-ID.
    Si se envía un valor no vacío pero inválido (no entero positivo), lanza PermissionDenied.
    """
    if raw_value is None:
        return None
    text = str(raw_value).strip()
    if not text:
        return None
    try:
        cid = int(text)
    except (ValueError, TypeError) as exc:
        raise PermissionDenied(
            "El identificador de empresa en X-Company-ID es inválido."
        ) from exc
    if cid <= 0:
        raise PermissionDenied(
            "El identificador de empresa en X-Company-ID debe ser positivo."
        )
    return cid


def has_direct_company_field(model) -> bool:
    """Indica si el modelo posee directamente el campo ForeignKey 'company'."""
    if not model:
        return False
    try:
        from apps.core.models.tenant_model import TenantModel

        if issubclass(model, TenantModel):
            return True
    except Exception:
        pass
    fields = {f.name for f in getattr(model._meta, "fields", ())}
    return "company" in fields or "company_id" in fields


def is_tenant_model(model) -> bool:
    """
    Determina si un modelo opera bajo ámbito multi-empresa (directo o heredado).
    """
    if not model:
        return False
    if has_direct_company_field(model):
        return True
    key = (model._meta.app_label, model.__name__)
    return key in INDIRECT_TENANT_RELATION_MAP or key in SPECIAL_TENANT_MODELS


def apply_tenant_filter(
    qs: Optional[QuerySet],
    *,
    company_id: Any = None,
    company_ids: Optional[Iterable[Any]] = None,
) -> Optional[QuerySet]:
    """
    Aplica filtro multi-tenant estricto al QuerySet según la naturaleza del modelo.
    Si no recibe un company_id o lista válida para un modelo tenant, retorna qs.none() (Fail-Closed).
    """
    if qs is None:
        return qs
    model = getattr(qs, "model", None)
    if not model:
        return qs

    cid = extract_company_id(company_id) if company_id is not None else None
    cids = None
    if company_ids is not None:
        cids = [extract_company_id(c) for c in company_ids]
        cids = [c for c in cids if c is not None]

    if cid is None and not cids:
        return qs.none() if is_tenant_model(model) else qs

    def build_lookup(field_path: str) -> dict[str, Any]:
        return {f"{field_path}__in": cids} if cids is not None else {field_path: cid}

    # 1. Modelos con relación directa 'company' (incluye TenantModel, Role nullable, etc.)
    if has_direct_company_field(model):
        return qs.filter(**build_lookup("company_id"))

    key = (model._meta.app_label, model.__name__)

    # 2. Modelos con ruta directa en el grafo relacional hacia CompanyInfo
    rel_path = INDIRECT_TENANT_RELATION_MAP.get(key)
    if rel_path:
        filtered = qs.filter(**build_lookup(rel_path))
        if "__" in rel_path:
            return filtered.distinct()
        return filtered

    # 3. Payment: pertenece a empresa vía Sale, Purchase o CashMovement -> CashSession
    if key == ("cash", "Payment"):
        if cids is not None:
            return qs.filter(
                Q(sale__company_id__in=cids)
                | Q(purchase__company_id__in=cids)
                | Q(cash_movements__cash_session__company_id__in=cids)
            ).distinct()
        return qs.filter(
            Q(sale__company_id=cid)
            | Q(purchase__company_id=cid)
            | Q(cash_movements__cash_session__company_id=cid)
        ).distinct()

    # 4. User: aislado estrictamente por membresías activas en estado ACTIVE
    if key == ("users", "User"):
        base_kwargs: dict[str, Any] = {
            "memberships__is_active": True,
            "memberships__status": "ACTIVE",
        }
        base_kwargs.update(build_lookup("memberships__company_id"))
        return qs.filter(**base_kwargs).distinct()

    # 5. UserRole: usuario perteneciente a la empresa (y rol de la empresa o plantilla del sistema)
    if key == ("users", "UserRole"):
        user_kwargs: dict[str, Any] = {
            "user__memberships__is_active": True,
            "user__memberships__status": "ACTIVE",
        }
        user_kwargs.update(build_lookup("user__memberships__company_id"))
        if cids is not None:
            role_q = Q(role__company_id__in=cids) | Q(role__company__isnull=True)
        else:
            role_q = Q(role__company_id=cid) | Q(role__company__isnull=True)
        return qs.filter(role_q, **user_kwargs).distinct()

    return qs


def get_jwt_payload(request) -> dict[str, Any]:
    """Extrae de manera segura los claims JWT ya validados en request.auth o _jwt_payload."""
    auth = getattr(request, "auth", None)
    if auth is not None:
        if isinstance(auth, dict):
            return auth
        payload = getattr(auth, "payload", None)
        if isinstance(payload, dict):
            return payload
    cached_payload = getattr(request, "_jwt_payload", None)
    if isinstance(cached_payload, dict):
        return cached_payload
    return {}


def get_impersonated_company_id(request) -> Optional[int]:
    """
    Si la petición usa un token JWT de impersonación de soporte, retorna el
    company_id al que está estrictamente confinada la sesión.
    """
    payload = get_jwt_payload(request)
    if not payload.get("is_impersonated"):
        return None
    return extract_company_id(
        payload.get("impersonated_company") or payload.get("company_id")
    )


def get_header_company_raw(request) -> Any:
    headers = getattr(request, "headers", None) or {}
    return (
        headers.get("X-Company-ID")
        or headers.get("x-company-id")
        or request.META.get("HTTP_X_COMPANY_ID")
    )


def get_query_company_raw(request) -> Any:
    if hasattr(request, "query_params"):
        return request.query_params.get("company_id")
    if hasattr(request, "GET"):
        return request.GET.get("company_id")
    return None


def validate_user_company_access(user, company_id: int):
    """
    Verifica que un usuario autenticado tenga acceso autorizado a `company_id`:
    - Empresa activa (is_active=True y no CANCELLED).
    - Superusuario global O membresía activa (is_active=True, status='ACTIVE').
    Retorna `(company, membership)` o lanza `PermissionDenied`.
    """
    from apps.company_info.models import CompanyInfo
    from apps.users.models import CompanyMembership

    if getattr(user, "is_superuser", False):
        company = CompanyInfo.objects.filter(pk=company_id, is_active=True).first()
        if not company:
            raise PermissionDenied(
                "La empresa solicitada no existe o se encuentra inactiva."
            )
        return company, None

    if not hasattr(user, "memberships"):
        raise PermissionDenied(
            "No tiene permisos ni membresía empresarial para acceder a esta organización."
        )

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
    if not membership:
        raise PermissionDenied(
            "No tiene acceso a la empresa solicitada o su membresía se encuentra inactiva."
        )
    return membership.company, membership


def resolve_authorized_company_id(
    request,
    *,
    allow_query_match_check: bool = True,
) -> Optional[int]:
    """
    Resuelve y autoriza el ID de empresa activa para la petición actual.

    Reglas de seguridad innegociables:
    - NUNCA acepta `?company_id=` como fuente de autoridad de tenant.
    - Si `?company_id=` viene presente y difiere del tenant autorizado (o no está
      autorizado), rechaza con PermissionDenied (protección anti-IDOR por query string).
    - Si el token JWT es de impersonación (`is_impersonated=True`), confina al tenant
      impersonado y bloquea cualquier cambio vía headers/query.
    - Valida membresía activa para todo usuario no superusuario.
    - Si el usuario pertenece a exactamente una empresa activa y no envió encabezado,
      resuelve automáticamente dicha empresa.
    """
    from apps.core.context import get_current_company_id

    if not request:
        return get_current_company_id()

    user = getattr(request, "user", None)
    if not user or not getattr(user, "is_authenticated", False):
        return None

    impersonated_cid = get_impersonated_company_id(request)
    raw_header = get_header_company_raw(request)
    header_cid = parse_header_company_id(raw_header) if raw_header is not None else None

    raw_query = get_query_company_raw(request)
    query_cid = (
        parse_header_company_id(raw_query)
        if allow_query_match_check and raw_query is not None
        else None
    )

    preattached_cid = extract_company_id(getattr(request, "company_id", None))

    # 1. Sesión de impersonación: empresa estrictamente fijada en el claim JWT
    if impersonated_cid is not None:
        if header_cid is not None and header_cid != impersonated_cid:
            raise PermissionDenied(
                "No está permitido cambiar de empresa durante una sesión de impersonación."
            )
        if query_cid is not None and query_cid != impersonated_cid:
            raise PermissionDenied(
                "No está permitido consultar otra empresa durante una sesión de impersonación."
            )
        if preattached_cid is not None and preattached_cid != impersonated_cid:
            raise PermissionDenied(
                "Contexto de empresa inconsistente con el token de impersonación."
            )
        # Durante impersonación permitimos el company_id del token firmado (validando que la empresa exista activa)
        from apps.company_info.models import CompanyInfo

        company = CompanyInfo.objects.filter(
            pk=impersonated_cid, is_active=True
        ).first()
        if not company:
            raise PermissionDenied(
                "La empresa de la sesión de impersonación no existe o está inactiva."
            )
        request.company = company
        request.company_id = company.pk
        request._tenant_verified = True
        return company.pk

    # Si ya fue resuelto y verificado previamente en esta petición
    if getattr(request, "_tenant_verified", False) and preattached_cid is not None:
        if query_cid is not None and query_cid != preattached_cid:
            raise PermissionDenied(
                "El parámetro company_id no coincide con la empresa activa autorizada."
            )
        return preattached_cid

    # Determinar candidato (priorizando X-Company-ID / Python preattached en tests sin middleware)
    middleware_ran = getattr(request, "_tenant_middleware_ran", False)
    if preattached_cid is None and not middleware_ran:
        preattached_cid = extract_company_id(getattr(request, "company", None))

    candidate_cid = header_cid or preattached_cid

    if candidate_cid is not None:
        if (
            header_cid is not None
            and preattached_cid is not None
            and header_cid != preattached_cid
        ):
            raise PermissionDenied("Conflicto de contexto empresarial en la petición.")
        if query_cid is not None and query_cid != candidate_cid:
            raise PermissionDenied(
                "No está permitido manipular el parámetro company_id para acceder a otra empresa."
            )
        from django.conf import settings as django_settings

        # Solo permitir request.company pre-inyectado en Python puro durante tests unitarios
        # sin middleware cuando el usuario de prueba no posee membresías creadas.
        allow_synthetic_company = (
            not middleware_ran
            and header_cid is None
            and query_cid is None
            and getattr(django_settings, "TESTING", False)
            and hasattr(request, "company")
            and getattr(request, "company", None) is not None
            and (
                not hasattr(user, "memberships")
                or not user.memberships.filter(is_active=True).exists()
            )
        )
        if allow_synthetic_company:
            from apps.company_info.models import CompanyInfo

            company = CompanyInfo.objects.filter(
                pk=candidate_cid, is_active=True
            ).first()
            if not company:
                raise PermissionDenied(
                    "La empresa solicitada no existe o se encuentra inactiva."
                )
            request.company = company
            request.company_id = company.pk
            request._tenant_verified = True
            return company.pk

        company, membership = validate_user_company_access(user, candidate_cid)
        request.company = company
        request.company_id = company.pk
        if membership is not None:
            request.membership = membership
        request._tenant_verified = True
        return company.pk

    # Si el cliente envió ?company_id= sin encabezado X-Company-ID, validarlo estrictamente (nunca bypass)
    if query_cid is not None:
        validate_user_company_access(user, query_cid)
        # Incluso si tiene acceso (p.ej. multiempresa o superusuario), validar que no eluda selección explícita en mutaciones o multiempresa
        if not getattr(user, "is_superuser", False) and hasattr(user, "memberships"):
            from apps.users.models import CompanyMembership

            active_count = user.memberships.filter(
                is_active=True,
                status=CompanyMembership.MembershipStatus.ACTIVE,
                company__is_active=True,
            ).count()
            if active_count > 1:
                raise PermissionDenied(
                    "Debe especificar la empresa activa mediante el encabezado X-Company-ID."
                )

    # 2. ContextVar activo (si pertenece a la empresa actual)
    ctx_cid = extract_company_id(get_current_company_id())
    if ctx_cid is not None:
        company, membership = validate_user_company_access(user, ctx_cid)
        request.company = company
        request.company_id = company.pk
        if membership is not None:
            request.membership = membership
        request._tenant_verified = True
        return company.pk

    # 3. Auto-resolución segura únicamente cuando existe exactamente 1 membresía activa
    if hasattr(user, "memberships"):
        from apps.company_info.models import CompanyInfo
        from apps.users.models import CompanyMembership

        active_memberships = (
            user.memberships.filter(
                is_active=True,
                status=CompanyMembership.MembershipStatus.ACTIVE,
                company__is_active=True,
            )
            .exclude(company__status=CompanyInfo.CompanyStatus.CANCELLED)
            .select_related("company", "role")
        )
        if active_memberships.count() == 1:
            single = active_memberships.first()
            if query_cid is not None and query_cid != single.company_id:
                raise PermissionDenied(
                    "El parámetro company_id no pertenece a su empresa activa."
                )
            request.company = single.company
            request.company_id = single.company_id
            request.membership = single
            request._tenant_verified = True
            return single.company_id

    return None


def get_user_active_company_ids(user) -> list[int]:
    """Retorna la lista de IDs de empresas activas donde el usuario posee membresía ACTIVE."""
    if not user or not getattr(user, "is_authenticated", False):
        return []
    if not hasattr(user, "memberships"):
        return []
    from apps.company_info.models import CompanyInfo
    from apps.users.models import CompanyMembership

    return list(
        user.memberships.filter(
            is_active=True,
            status=CompanyMembership.MembershipStatus.ACTIVE,
            company__is_active=True,
        )
        .exclude(company__status=CompanyInfo.CompanyStatus.CANCELLED)
        .values_list("company_id", flat=True)
    )


def ensure_belongs_to_company(
    instance, company_id: Optional[int], *, label: str = "Registro"
) -> None:
    """
    Valida que una instancia relacionada pertenezca al mismo tenant antes de asociarla.
    Previene referencias cruzadas entre empresas en servicios y serializers.
    """
    if instance is None or company_id is None:
        return
    cid = extract_company_id(company_id)
    inst_cid = extract_company_id(getattr(instance, "company_id", None))
    if inst_cid is None and hasattr(instance, "product"):
        inst_cid = extract_company_id(getattr(instance.product, "company_id", None))
    elif inst_cid is None and hasattr(instance, "account"):
        inst_cid = extract_company_id(getattr(instance.account, "company_id", None))
    elif inst_cid is None and hasattr(instance, "cash_register"):
        inst_cid = extract_company_id(
            getattr(instance.cash_register, "company_id", None)
        )
    elif inst_cid is None and hasattr(instance, "cash_session"):
        inst_cid = extract_company_id(
            getattr(instance.cash_session, "company_id", None)
        )

    if inst_cid is not None and cid is not None and inst_cid != cid:
        raise DjangoValidationError(
            {
                "company": (
                    f"{label} pertenece a otra empresa y no puede utilizarse "
                    "en el contexto de la empresa activa."
                )
            }
        )

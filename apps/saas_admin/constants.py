"""
Catálogo canónico de permisos y perfiles administrativos del equipo interno SaaS.
Módulo sin dependencias de modelos/DRF para evitar importaciones circulares.
"""

SAAS_PERMISSION_CATALOG: tuple[dict[str, str], ...] = (
    {
        "code": "saas.dashboard.view",
        "label": "Ver Dashboard SaaS",
        "module": "dashboard",
    },
    {
        "code": "saas.tenants.view",
        "label": "Consultar Empresas y Detalle",
        "module": "tenants",
    },
    {
        "code": "saas.tenants.create",
        "label": "Registrar Nuevas Empresas",
        "module": "tenants",
    },
    {
        "code": "saas.tenants.update",
        "label": "Editar Información de Empresas",
        "module": "tenants",
    },
    {
        "code": "saas.tenants.suspend",
        "label": "Suspender / Reactivar Empresas",
        "module": "tenants",
    },
    {
        "code": "saas.tenants.extend_trial",
        "label": "Extender Períodos de Prueba",
        "module": "tenants",
    },
    {
        "code": "saas.tenants.impersonate",
        "label": "Soporte Técnico Asistido (Impersonación)",
        "module": "tenants",
    },
    {
        "code": "saas.plans.view",
        "label": "Consultar Catálogo de Planes",
        "module": "plans",
    },
    {
        "code": "saas.plans.manage",
        "label": "Crear, Editar y Activar Planes",
        "module": "plans",
    },
    {
        "code": "saas.subscriptions.view",
        "label": "Consultar Suscripciones y Cuotas",
        "module": "subscriptions",
    },
    {
        "code": "saas.subscriptions.manage",
        "label": "Asignar, Cambiar Plan y Renovar Suscripciones",
        "module": "subscriptions",
    },
    {
        "code": "saas.versions.view",
        "label": "Consultar Versiones del Sistema",
        "module": "versions",
    },
    {
        "code": "saas.versions.manage",
        "label": "Publicar y Gestionar Versiones",
        "module": "versions",
    },
    {
        "code": "saas.finance.view",
        "label": "Consultar Ingresos y Pagos",
        "module": "finance",
    },
    {
        "code": "saas.metrics.view",
        "label": "Consultar Métricas Globales (MRR)",
        "module": "metrics",
    },
    {
        "code": "saas.audit.view",
        "label": "Consultar Auditoría Global",
        "module": "audit",
    },
    {
        "code": "saas.team.view",
        "label": "Ver Equipo Interno SaaS",
        "module": "team",
    },
    {
        "code": "saas.team.manage",
        "label": "Administrar Equipo Interno SaaS",
        "module": "team",
    },
)

SAAS_PERMISSION_CODES: tuple[str, ...] = tuple(
    item["code"] for item in SAAS_PERMISSION_CATALOG
)

PROFILE_ROLE_MAPPING: dict[str, dict] = {
    "SUPERADMIN": {
        "role_name": "SaaS Superadmin",
        "label": "Propietario / Superadministrador",
        "description": "Control global de la plataforma, gestión de equipo, suscripciones y seguridad.",
        "permissions": {"*": True},
        "is_superuser": True,
    },
    "SUPPORT": {
        "role_name": "SaaS Soporte Técnico",
        "label": "Soporte Técnico",
        "description": "Atención de incidencias, impersonación asistida de empresas y diagnóstico.",
        "permissions": {
            "saas.dashboard.view": True,
            "saas.tenants.view": True,
            "saas.tenants.impersonate": True,
            "saas.subscriptions.view": True,
            "saas.versions.view": True,
        },
        "is_superuser": False,
    },
    "SALES": {
        "role_name": "SaaS Ventas y Comercial",
        "label": "Ventas y Comercial",
        "description": "Alta comercial de empresas, suscripciones, planes y extensión de pruebas.",
        "permissions": {
            "saas.dashboard.view": True,
            "saas.tenants.view": True,
            "saas.tenants.create": True,
            "saas.tenants.update": True,
            "saas.tenants.extend_trial": True,
            "saas.plans.view": True,
            "saas.subscriptions.view": True,
            "saas.subscriptions.manage": True,
        },
        "is_superuser": False,
    },
    "FINANCE": {
        "role_name": "SaaS Finanzas",
        "label": "Finanzas y Facturación SaaS",
        "description": "Métricas financieras, recaudación, suscripciones y auditoría operativa.",
        "permissions": {
            "saas.dashboard.view": True,
            "saas.tenants.view": True,
            "saas.plans.view": True,
            "saas.subscriptions.view": True,
            "saas.finance.view": True,
            "saas.metrics.view": True,
            "saas.audit.view": True,
        },
        "is_superuser": False,
    },
}


def resolve_profile_from_role_name(role_name: str | None) -> str:
    """Traduce el nombre de un rol de sistema SaaS al código de perfil canónico."""
    if not role_name:
        return "STAFF"
    upper = role_name.strip().upper()
    if "SUPERADMIN" in upper:
        return "SUPERADMIN"
    if "SOPORTE" in upper or "SUPPORT" in upper:
        return "SUPPORT"
    if "VENTAS" in upper or "COMERCIAL" in upper or "SALES" in upper:
        return "SALES"
    if "FINANZAS" in upper or "FINANCE" in upper:
        return "FINANCE"
    return "STAFF"

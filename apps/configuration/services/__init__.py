from .configuration_cache_service import ConfigurationCacheService
from .global_parameter_service import GlobalParameterService
from .software_version_service import SoftwareVersionService

__all__ = [
    "GlobalParameterService",
    "SoftwareVersionService",
    "CompanyParameterService",
    "ConfigurationCacheService",
]


def __getattr__(name: str):
    """
    Importación diferida (lazy) de CompanyParameterService para romper
    el ciclo de imports circular:
      selectors/__init__ → company_parameter_selector
        → services.configuration_cache_service (dispara services/__init__)
        → company_parameter_service → selectors.company_parameter_selector (parcial)

    Con __getattr__, services/__init__.py se carga sin intentar importar
    CompanyParameterService; éste se resuelve la primera vez que se accede.
    """
    if name == "CompanyParameterService":
        from .company_parameter_service import CompanyParameterService

        globals()["CompanyParameterService"] = CompanyParameterService
        return CompanyParameterService
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

import logging
from typing import Any, Optional

from django.core.cache import cache
from django.db import transaction

logger = logging.getLogger(__name__)


class ConfigurationCacheService:
    """
    Servicio centralizado para la gestión de caché de configuración con aislamiento Multi-Tenant.
    Garantiza aislamiento estricto entre empresas, centralización de claves y
    despacho de invalidaciones post-commit transaccional (transaction.on_commit).
    """

    DEFAULT_TTL = 3600  # 1 hora

    @staticmethod
    def get_company_parameter_key(company_id: int, key: str) -> str:
        """Genera la clave de caché aislada para un parámetro de una empresa."""
        norm_key = key.strip().upper() if key else ""
        return f"company_parameter:{company_id}:{norm_key}"

    @staticmethod
    def get_company_all_parameters_key(company_id: int) -> str:
        """Genera la clave de caché para el diccionario completo de parámetros de una empresa."""
        return f"company_parameters_all:{company_id}"

    @staticmethod
    def get_system_parameter_key(key: str) -> str:
        """Genera la clave de caché para un parámetro global del SaaS."""
        norm_key = key.strip().upper() if key else ""
        return f"system_parameter:{norm_key}"

    @classmethod
    def get_company_parameter(cls, company_id: int, key: str) -> Optional[Any]:
        """Obtiene de caché un parámetro específico de empresa."""
        cache_key = cls.get_company_parameter_key(company_id, key)
        return cache.get(cache_key)

    @classmethod
    def set_company_parameter(
        cls, company_id: int, key: str, value: Any, timeout: int = DEFAULT_TTL
    ) -> None:
        """Almacena en caché un parámetro empresarial con clave aislada."""
        cache_key = cls.get_company_parameter_key(company_id, key)
        cache.set(cache_key, value, timeout=timeout)

    @classmethod
    def get_company_all(cls, company_id: int) -> Optional[dict]:
        """Obtiene de caché el conjunto completo de parámetros de la empresa."""
        cache_key = cls.get_company_all_parameters_key(company_id)
        return cache.get(cache_key)

    @classmethod
    def set_company_all(
        cls, company_id: int, data: dict, timeout: int = DEFAULT_TTL
    ) -> None:
        """Almacena en caché el catálogo procesado de la empresa."""
        cache_key = cls.get_company_all_parameters_key(company_id)
        cache.set(cache_key, data, timeout=timeout)

    @classmethod
    def invalidate_company_parameter(
        cls, company_id: int, key: str, defer_to_commit: bool = True
    ) -> None:
        """
        Invalida la caché de un parámetro empresarial y su catálogo agrupado.
        Utiliza transaction.on_commit para evitar lecturas sucias ante fallos transaccionales.
        """
        single_key = cls.get_company_parameter_key(company_id, key)
        all_key = cls.get_company_all_parameters_key(company_id)

        def _do_invalidate():
            cache.delete(single_key)
            cache.delete(all_key)
            logger.debug(
                "Caché de parámetro invalidada: %s, %s", single_key, all_key
            )

        connection = transaction.get_connection()
        if defer_to_commit and connection.in_atomic_block:
            transaction.on_commit(_do_invalidate)
        else:
            _do_invalidate()

    @classmethod
    def invalidate_all_company_parameters(
        cls, company_id: int, defer_to_commit: bool = True
    ) -> None:
        """Invalida toda la caché agrupada de una empresa."""
        all_key = cls.get_company_all_parameters_key(company_id)

        def _do_invalidate():
            cache.delete(all_key)

        connection = transaction.get_connection()
        if defer_to_commit and connection.in_atomic_block:
            transaction.on_commit(_do_invalidate)
        else:
            _do_invalidate()

    @classmethod
    def invalidate_global_parameter(
        cls, key: str, defer_to_commit: bool = True
    ) -> None:
        """Invalida la clave de un parámetro global del sistema."""
        norm_key = key.strip().upper() if key else ""
        sys_key = cls.get_system_parameter_key(norm_key)
        legacy_key = f"global_param_{norm_key}"

        def _do_invalidate():
            cache.delete(sys_key)
            cache.delete(legacy_key)

        connection = transaction.get_connection()
        if defer_to_commit and connection.in_atomic_block:
            transaction.on_commit(_do_invalidate)
        else:
            _do_invalidate()

import logging
from typing import Any, Optional

from django.conf import settings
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
    _TRACKED_KEYS_PREFIX = "company_param_tracked_keys:"
    _TRACKED_COMPANIES_KEY = "cfg_tracked_companies"

    @staticmethod
    def _safe_cache_get(cache_key: str, default: Any = None) -> Any:
        try:
            return cache.get(cache_key, default)
        except Exception:
            logger.warning(
                "Fallo al leer clave de caché '%s'.", cache_key, exc_info=True
            )
            return default

    @staticmethod
    def _safe_cache_set(cache_key: str, value: Any, timeout: int = DEFAULT_TTL) -> None:
        try:
            cache.set(cache_key, value, timeout=timeout)
        except Exception:
            logger.warning(
                "Fallo al escribir clave de caché '%s'.", cache_key, exc_info=True
            )

    @staticmethod
    def _safe_cache_delete(cache_key: str) -> None:
        try:
            cache.delete(cache_key)
        except Exception:
            logger.warning(
                "Fallo al invalidar clave de caché '%s'.", cache_key, exc_info=True
            )

    @classmethod
    def _track_company_key(cls, company_id: int, norm_key: str) -> None:
        tracked_key = f"{cls._TRACKED_KEYS_PREFIX}{company_id}"
        keys = set(cls._safe_cache_get(tracked_key, set()) or set())
        if norm_key not in keys:
            keys.add(norm_key)
            cls._safe_cache_set(tracked_key, keys, timeout=cls.DEFAULT_TTL * 2)

    @classmethod
    def _track_company_id(cls, company_id: int) -> None:
        companies = set(cls._safe_cache_get(cls._TRACKED_COMPANIES_KEY, set()) or set())
        if company_id not in companies:
            companies.add(company_id)
            cls._safe_cache_set(
                cls._TRACKED_COMPANIES_KEY, companies, timeout=cls.DEFAULT_TTL * 2
            )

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
    def get_company_operational_key(company_id: int) -> str:
        """Genera la clave de caché para los parámetros operativos de una empresa."""
        return f"company_parameters_operational:{company_id}"

    @staticmethod
    def get_system_parameter_key(key: str) -> str:
        """Genera la clave de caché para un parámetro global del SaaS."""
        norm_key = key.strip().upper() if key else ""
        return f"system_parameter:{norm_key}"

    @staticmethod
    def get_legacy_global_parameter_key(key: str) -> str:
        """Clave legacy conservada para compatibilidad con GlobalParameterSelector."""
        norm_key = key.strip().upper() if key else ""
        return f"global_param_{norm_key}"

    @classmethod
    def get_company_parameter(cls, company_id: int, key: str) -> Optional[Any]:
        """Obtiene de caché un parámetro específico de empresa."""
        cache_key = cls.get_company_parameter_key(company_id, key)
        return cls._safe_cache_get(cache_key)

    @classmethod
    def set_company_parameter(
        cls, company_id: int, key: str, value: Any, timeout: int = DEFAULT_TTL
    ) -> None:
        """Almacena en caché un parámetro empresarial con clave aislada."""
        norm_key = key.strip().upper() if key else ""
        cache_key = cls.get_company_parameter_key(company_id, norm_key)
        cls._safe_cache_set(cache_key, value, timeout=timeout)
        if norm_key:
            cls._track_company_key(company_id, norm_key)
        cls._track_company_id(company_id)

    @classmethod
    def get_company_all(cls, company_id: int) -> Optional[dict]:
        """Obtiene de caché el conjunto completo de parámetros de la empresa."""
        cache_key = cls.get_company_all_parameters_key(company_id)
        return cls._safe_cache_get(cache_key)

    @classmethod
    def set_company_all(
        cls, company_id: int, data: dict, timeout: int = DEFAULT_TTL
    ) -> None:
        """Almacena en caché el catálogo procesado de la empresa."""
        cache_key = cls.get_company_all_parameters_key(company_id)
        cls._safe_cache_set(cache_key, data, timeout=timeout)
        cls._track_company_id(company_id)

    @classmethod
    def get_company_operational(cls, company_id: int) -> Optional[dict]:
        """Obtiene de caché el bundle operativo de una empresa."""
        cache_key = cls.get_company_operational_key(company_id)
        return cls._safe_cache_get(cache_key)

    @classmethod
    def set_company_operational(
        cls, company_id: int, data: dict, timeout: int = DEFAULT_TTL
    ) -> None:
        """Almacena en caché el bundle operativo de una empresa."""
        cache_key = cls.get_company_operational_key(company_id)
        cls._safe_cache_set(cache_key, data, timeout=timeout)
        cls._track_company_id(company_id)

    @classmethod
    def get_global_parameter(cls, key: str) -> Optional[Any]:
        """Obtiene de caché un parámetro global del sistema."""
        legacy_key = cls.get_legacy_global_parameter_key(key)
        val = cls._safe_cache_get(legacy_key)
        if val is not None:
            return val
        return cls._safe_cache_get(cls.get_system_parameter_key(key))

    @classmethod
    def set_global_parameter(
        cls, key: str, value: Any, timeout: int = DEFAULT_TTL
    ) -> None:
        """Almacena en caché un parámetro global sincronizando clave legacy y canónica."""
        cls._safe_cache_set(
            cls.get_legacy_global_parameter_key(key), value, timeout=timeout
        )
        cls._safe_cache_set(cls.get_system_parameter_key(key), value, timeout=timeout)

    @classmethod
    def invalidate_company_parameter(
        cls, company_id: int, key: str, defer_to_commit: bool = True
    ) -> None:
        """
        Invalida la caché de un parámetro empresarial y sus bundles agrupados.
        Utiliza transaction.on_commit para evitar lecturas sucias ante fallos transaccionales.
        """
        single_key = cls.get_company_parameter_key(company_id, key)
        all_key = cls.get_company_all_parameters_key(company_id)
        op_key = cls.get_company_operational_key(company_id)

        def _do_invalidate():
            cls._safe_cache_delete(single_key)
            cls._safe_cache_delete(all_key)
            cls._safe_cache_delete(op_key)
            logger.debug(
                "Caché de parámetro invalidada: %s, %s, %s", single_key, all_key, op_key
            )

        connection = transaction.get_connection()
        if (
            defer_to_commit
            and connection.in_atomic_block
            and not getattr(settings, "TESTING", False)
        ):
            transaction.on_commit(_do_invalidate)
        else:
            _do_invalidate()

    @classmethod
    def invalidate_all_company_parameters(
        cls,
        company_id: int,
        keys: Optional[list[str]] = None,
        defer_to_commit: bool = True,
    ) -> None:
        """Invalida toda la caché (agrupada e individual) de una empresa sin afectar a otras."""
        from apps.configuration.constants import COMPANY_PARAMETERS_CATALOG

        all_key = cls.get_company_all_parameters_key(company_id)
        op_key = cls.get_company_operational_key(company_id)
        tracked_key = f"{cls._TRACKED_KEYS_PREFIX}{company_id}"

        keys_to_clear = set(COMPANY_PARAMETERS_CATALOG.keys())
        if keys:
            keys_to_clear.update(k.strip().upper() for k in keys if k)
        tracked = cls._safe_cache_get(tracked_key, set()) or set()
        keys_to_clear.update(tracked)

        single_keys = [
            cls.get_company_parameter_key(company_id, k) for k in keys_to_clear
        ]

        def _do_invalidate():
            cls._safe_cache_delete(all_key)
            cls._safe_cache_delete(op_key)
            cls._safe_cache_delete(tracked_key)
            for s_key in single_keys:
                cls._safe_cache_delete(s_key)

        connection = transaction.get_connection()
        if (
            defer_to_commit
            and connection.in_atomic_block
            and not getattr(settings, "TESTING", False)
        ):
            transaction.on_commit(_do_invalidate)
        else:
            _do_invalidate()

    @classmethod
    def invalidate_global_parameter(
        cls, key: str, defer_to_commit: bool = True
    ) -> None:
        """
        Invalida la clave de un parámetro global del sistema y los bundles agrupados
        empresariales que pudieran haber heredado su valor.
        """
        norm_key = key.strip().upper() if key else ""
        sys_key = cls.get_system_parameter_key(norm_key)
        legacy_key = cls.get_legacy_global_parameter_key(norm_key)
        companies = set(cls._safe_cache_get(cls._TRACKED_COMPANIES_KEY, set()) or set())

        def _do_invalidate():
            cls._safe_cache_delete(sys_key)
            cls._safe_cache_delete(legacy_key)
            for cid in companies:
                cls._safe_cache_delete(cls.get_company_all_parameters_key(cid))
                cls._safe_cache_delete(cls.get_company_operational_key(cid))

        connection = transaction.get_connection()
        if (
            defer_to_commit
            and connection.in_atomic_block
            and not getattr(settings, "TESTING", False)
        ):
            transaction.on_commit(_do_invalidate)
        else:
            _do_invalidate()

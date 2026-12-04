"""
Contexto de ejecución para Multi-Tenancy y Trazabilidad de Peticiones.
Utiliza contextvars para almacenar de forma segura y aislada (thread-safe y async-safe)
el identificador de la empresa activa y el Request-ID durante el ciclo de vida HTTP.
"""

import contextvars
from typing import Optional

_current_company_id: contextvars.ContextVar[Optional[int]] = contextvars.ContextVar(
    "current_company_id", default=None
)
_current_request_id: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "current_request_id", default=None
)


def get_current_company_id() -> Optional[int]:
    """Retorna el ID de la empresa activa en el contexto actual, o None si no hay."""
    return _current_company_id.get()


def set_current_company_id(company_id: Optional[int]) -> contextvars.Token:
    """Establece el ID de la empresa activa en el contexto actual."""
    return _current_company_id.set(company_id)


def reset_current_company_id(token: contextvars.Token) -> None:
    """Restaura el contexto de la empresa anterior al token dado."""
    _current_company_id.reset(token)


def get_current_request_id() -> Optional[str]:
    """Retorna el Correlation/Request ID de la petición actual, o None."""
    return _current_request_id.get()


def set_current_request_id(request_id: Optional[str]) -> contextvars.Token:
    """Establece el Correlation/Request ID de la petición actual."""
    return _current_request_id.set(request_id)


def reset_current_request_id(token: contextvars.Token) -> None:
    """Restaura el Request ID anterior al token dado."""
    _current_request_id.reset(token)

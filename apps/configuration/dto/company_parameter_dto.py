from dataclasses import dataclass
from typing import Any, Optional


@dataclass(frozen=True, slots=True)
class CompanyParameterCreateDto:
    """
    DTO para la creación de un parámetro empresarial.
    """

    company_id: int
    key: str
    value: Any
    data_type: str
    category: str
    description: Optional[str] = ""


@dataclass(frozen=True, slots=True)
class CompanyParameterUpdateDto:
    """
    DTO para la actualización de un parámetro empresarial existente.
    """

    value: Optional[Any] = None
    data_type: Optional[str] = None
    category: Optional[str] = None
    description: Optional[str] = None


@dataclass(frozen=True, slots=True)
class CompanyParameterBulkItemDto:
    """
    DTO para un elemento de actualización masiva por categoría.
    """

    key: str
    value: Any
    data_type: Optional[str] = None
    category: Optional[str] = None
    description: Optional[str] = None

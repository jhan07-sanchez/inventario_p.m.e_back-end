from typing import Any, Optional

TRUE_VALUES = {
    "true",
    "1",
    "t",
    "yes",
    "y",
    "on",
}

FALSE_VALUES = {
    "false",
    "0",
    "f",
    "no",
    "n",
    "off",
}


def parse_bool(value: Any) -> Optional[bool]:
    """
    Convierte un parámetro booleano recibido desde URL o JSON
    en un valor booleano nativo (True, False o None).
    """

    if value is None:
        return None

    if isinstance(value, bool):
        return value

    if isinstance(value, int) and value in (0, 1):
        return bool(value)

    if not isinstance(value, str):
        return None

    normalized = value.strip().lower()

    if normalized in TRUE_VALUES:
        return True

    if normalized in FALSE_VALUES:
        return False

    return None

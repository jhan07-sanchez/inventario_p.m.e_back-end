"""
inventario-pme Permission Builder
===========================

Agrupa los permisos efectivos del usuario por módulo para
facilitar su consumo desde el frontend.
"""

from __future__ import annotations

from apps.core.security.registry import SecurityRegistry


class PermissionBuilder:
    """
    Builder que construye la estructura de permisos agrupados
    por módulo para entregar al frontend.
    """

    @staticmethod
    def build(effective_permissions: dict[str, bool]) -> dict[str, dict[str, bool]]:
        """
        Agrupa los permisos efectivos (excluyendo acciones) por módulo.

        Args:
            effective_permissions:
                Diccionario plano con todos los códigos de seguridad
                evaluados (ej. {"users.view": True, "users.export": False}).

        Returns:
            Diccionario anidado de permisos:
            {
                "users": {
                    "view": True,
                    "create": False
                }
            }
        """

        from apps.saas_admin.constants import SAAS_PERMISSION_CODES

        grouped_permissions: dict[str, dict[str, bool]] = {}

        # Obtenemos los códigos registrados como permisos (ERP + SaaS si presentes),
        # ignorando las acciones granulares.
        valid_erp_codes = set(SecurityRegistry.get_all_permission_codes())
        valid_saas_codes = set(SAAS_PERMISSION_CODES)

        for code, has_access in effective_permissions.items():
            if code in valid_erp_codes or code in valid_saas_codes:
                try:
                    module_name, perm_name = code.rsplit(".", 1)
                except ValueError:
                    # Ignorar si no sigue el formato modulo.permiso
                    continue

                if module_name not in grouped_permissions:
                    grouped_permissions[module_name] = {}

                grouped_permissions[module_name][perm_name] = bool(has_access)

        return grouped_permissions

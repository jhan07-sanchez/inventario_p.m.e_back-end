"""
Utilidades transaccionales seguras para operaciones críticas y caché.
"""

from collections.abc import Callable

from django.db import transaction


def run_post_commit(fn: Callable[[], None], *, defer_to_commit: bool = True) -> None:
    """
    Ejecuta `fn` únicamente después de que la transacción actual haga COMMIT.
    Si no existe transacción atómica activa o `defer_to_commit=False`, ejecuta de inmediato.
    Previene que transacciones fallidas/revertidas invaliden cachés o disparen efectos secundarios.
    """
    conn = transaction.get_connection()
    if defer_to_commit and conn.in_atomic_block:
        transaction.on_commit(fn)
    else:
        fn()

from decimal import (
    ROUND_CEILING,
    ROUND_FLOOR,
    ROUND_HALF_EVEN,
    ROUND_HALF_UP,
    Decimal,
)
from typing import Optional

from apps.configuration.services.company_parameter_service import (
    CompanyParameterService,
)


class MonetaryService:
    """
    Servicio centralizado para redondeo financiero, cálculo de impuestos
    y formateo monetario basado en la configuración de cada empresa.
    Evita discrepancias matemáticas entre Ventas, Compras, Facturación y Plantillas.
    """

    ROUNDING_MAP = {
        "HALF_UP": ROUND_HALF_UP,
        "HALF_EVEN": ROUND_HALF_EVEN,
        "FLOOR": ROUND_FLOOR,
        "CEILING": ROUND_CEILING,
    }

    @classmethod
    def get_rounding_context(cls, company_id: Optional[int] = None) -> dict:
        """Obtiene en un solo acceso cacheado los parámetros monetarios y fiscales."""
        bundle = CompanyParameterService.get_company_settings_bundle(
            company_id,
            (
                "DECIMAL_PLACES",
                "ROUNDING_MODE",
                "TAX_ENABLED",
                "DEFAULT_TAX_RATE",
                "TAX_NAME",
                "CURRENCY_CODE",
                "CURRENCY_SYMBOL",
            ),
        )
        return bundle

    @classmethod
    def round_amount(
        cls,
        amount: Decimal,
        company_id: Optional[int] = None,
        *,
        decimal_places: Optional[int] = None,
        rounding_mode: Optional[str] = None,
    ) -> Decimal:
        """
        Redondea un importe decimal respetando DECIMAL_PLACES y ROUNDING_MODE.
        Para modelos con decimal_places=2 en base de datos, mantiene cuantización
        compatible (p.ej. 0 decimales redondea a entero .00 si se requiere).
        """
        val = Decimal(str(amount)) if not isinstance(amount, Decimal) else amount

        if decimal_places is None or rounding_mode is None:
            ctx = cls.get_rounding_context(company_id)
            if decimal_places is None:
                decimal_places = int(ctx.get("DECIMAL_PLACES", 2) or 2)
            if rounding_mode is None:
                rounding_mode = str(ctx.get("ROUNDING_MODE", "HALF_UP") or "HALF_UP")

        places = max(0, min(int(decimal_places), 4))
        quant = Decimal("1") if places == 0 else Decimal(f"1e-{places}")
        mode = cls.ROUNDING_MAP.get(str(rounding_mode).upper(), ROUND_HALF_UP)

        rounded = val.quantize(quant, rounding=mode)
        # Mantener al menos 2 decimales de escala compatible con campos DecimalField(decimal_places=2)
        if places < 2:
            rounded = rounded.quantize(Decimal("0.01"), rounding=mode)
        return rounded

    @classmethod
    def calculate_tax(
        cls,
        taxable_base: Decimal,
        company_id: Optional[int] = None,
    ) -> Decimal:
        """Calcula el impuesto sobre la base imponible según TAX_ENABLED y DEFAULT_TAX_RATE."""
        base = (
            Decimal(str(taxable_base))
            if not isinstance(taxable_base, Decimal)
            else taxable_base
        )
        if base <= Decimal("0.00"):
            return Decimal("0.00")

        ctx = cls.get_rounding_context(company_id)
        if not ctx.get("TAX_ENABLED", True):
            return Decimal("0.00")

        raw_rate = Decimal(str(ctx.get("DEFAULT_TAX_RATE", "0.19") or "0"))
        # Soportar tasa ingresada como fracción (0.19) o porcentaje entero (> 1, ej. 19)
        rate = raw_rate / Decimal("100") if raw_rate > Decimal("1") else raw_rate
        if rate <= Decimal("0"):
            return Decimal("0.00")

        return cls.round_amount(
            base * rate,
            company_id=company_id,
            decimal_places=ctx.get("DECIMAL_PLACES"),
            rounding_mode=ctx.get("ROUNDING_MODE"),
        )

    @classmethod
    def format_money(
        cls,
        amount: Decimal | float | int | str,
        company_id: Optional[int] = None,
    ) -> str:
        """Formatea un valor monetario con el símbolo y decimales de la empresa."""
        ctx = cls.get_rounding_context(company_id)
        symbol = str(ctx.get("CURRENCY_SYMBOL", "$") or "$")
        places = max(0, min(int(ctx.get("DECIMAL_PLACES", 2) or 2), 4))
        try:
            val = Decimal(str(amount))
        except Exception:
            val = Decimal("0")
        rounded = val.quantize(
            Decimal("1") if places == 0 else Decimal(f"1e-{places}"),
            rounding=cls.ROUNDING_MAP.get(
                str(ctx.get("ROUNDING_MODE", "HALF_UP")).upper(), ROUND_HALF_UP
            ),
        )
        return f"{symbol}{rounded:,.{places}f}"

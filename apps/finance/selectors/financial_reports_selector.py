from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from django.db.models import F, Q, Sum
from django.db.models.functions import Coalesce, TruncDate
from django.utils import timezone

from apps.configuration.services.company_parameter_service import (
    CompanyParameterService,
)
from apps.finance.models.financial_account import FinancialAccount
from apps.finance.models.financial_movement import FinancialMovement
from apps.invoices.models import Invoice, InvoiceItem
from apps.products.models import Product
from apps.purchases.models import Purchase, PurchaseDetail
from apps.sales.models import Sale, SaleDetail

TWO_DECIMALS = Decimal("0.01")


def _q2(val: Decimal | int | str | None) -> Decimal:
    if val is None:
        return Decimal("0.00")
    dec = val if isinstance(val, Decimal) else Decimal(str(val))
    return dec.quantize(TWO_DECIMALS, rounding=ROUND_HALF_UP)


def _partner_name_from_sale(sale: Sale | None) -> str:
    if not sale or not sale.customer:
        return "Consumidor Final"
    c = sale.customer
    return (
        c.business_name
        or f"{c.first_name or ''} {c.last_name or ''}".strip()
        or c.document_number
        or f"Cliente #{c.pk}"
    )


def _partner_name_from_purchase(purchase: Purchase | None) -> str:
    if not purchase or not purchase.supplier:
        return "Proveedor"
    s = purchase.supplier
    return (
        s.business_name
        or f"{s.first_name or ''} {s.last_name or ''}".strip()
        or s.document_number
        or f"Proveedor #{s.pk}"
    )


class ProfitabilityReportSelector:
    """
    Selector de Rentabilidad Bruta (Fase 3.1).

    Principios contables y financieros:
    - Aislamiento estricto por empresa (company_id).
    - Fórmula: Utilidad Bruta = Ingresos Netos (sin IVA, descontando rebajas y NC) - Costo Histórico.
    - NO utiliza `Product.purchase_price` actual como costo histórico de ventas pasadas.
    - Evalúa primero compras recibidas/completadas cronológicas (`PurchaseDetail` <= fecha de venta)
      por promedio ponderado histórico; solo como referencia secundaria marca `HistoricalProduct`
      y declara explícitamente `is_definitive=False` cuando falta costo histórico real de compras.
    """

    VALID_GROUP_BY = ("product", "category", "day", "month", "sale")

    @classmethod
    def get_profitability_report(
        cls,
        *,
        company_id: int | None,
        date_from: date | None = None,
        date_to: date | None = None,
        product_id: int | None = None,
        category_id: int | None = None,
        group_by: str = "product",
    ) -> dict[str, Any]:
        if company_id is None:
            return cls._empty_report(group_by="product", date_from=date_from, date_to=date_to)

        clean_group = (group_by or "product").strip().lower()
        if clean_group not in cls.VALID_GROUP_BY:
            clean_group = "product"

        sales_details_qs = (
            SaleDetail.objects.select_related(
                "sale",
                "sale__customer",
                "product",
                "product__category",
            )
            .filter(
                sale__company_id=company_id,
                sale__status=Sale.SaleStatus.COMPLETED,
                sale__is_active=True,
                is_active=True,
            )
            .order_by("sale__sale_date", "id_sale_detail")
        )

        if date_from is not None:
            sales_details_qs = sales_details_qs.filter(sale__sale_date__date__gte=date_from)
        if date_to is not None:
            sales_details_qs = sales_details_qs.filter(sale__sale_date__date__lte=date_to)
        if product_id is not None:
            sales_details_qs = sales_details_qs.filter(product_id=product_id)
        if category_id is not None:
            sales_details_qs = sales_details_qs.filter(product__category_id=category_id)

        details = list(sales_details_qs)
        if not details:
            return cls._empty_report(
                group_by=clean_group,
                date_from=date_from,
                date_to=date_to,
            )

        sold_product_ids = sorted({d.product_id for d in details})
        sale_ids = sorted({d.sale_id for d in details})

        # 1. Notas Crédito / Débito emitidas sobre las ventas incluidas
        returned_map: dict[tuple[int, int], dict[str, Decimal]] = defaultdict(
            lambda: {
                "qty": Decimal("0.00"),
                "net_amount": Decimal("0.00"),
            }
        )
        sale_value_nc: dict[int, Decimal] = defaultdict(lambda: Decimal("0.00"))
        sale_value_nd: dict[int, Decimal] = defaultdict(lambda: Decimal("0.00"))

        note_items = (
            InvoiceItem.objects.select_related("invoice")
            .filter(
                invoice__company_id=company_id,
                invoice__sale_id__in=sale_ids,
                invoice__document_type__in=[
                    Invoice.DocumentType.CREDIT_NOTE,
                    Invoice.DocumentType.DEBIT_NOTE,
                ],
                invoice__status=Invoice.Status.ISSUED,
                invoice__is_active=True,
                deleted_at__isnull=True,
            )
        )
        for ni in note_items:
            inv = ni.invoice
            line_net = max(
                Decimal("0.00"),
                (ni.subtotal or Decimal("0.00")) - (ni.discount or Decimal("0.00")),
            )
            if inv.document_type == Invoice.DocumentType.CREDIT_NOTE:
                if ni.product_id is not None:
                    entry = returned_map[(inv.sale_id, ni.product_id)]
                    if inv.affects_inventory:
                        entry["qty"] += ni.quantity or Decimal("0.00")
                    entry["net_amount"] += line_net
                else:
                    sale_value_nc[inv.sale_id] += line_net
            elif inv.document_type == Invoice.DocumentType.DEBIT_NOTE:
                sale_value_nd[inv.sale_id] += line_net

        # 2. Historial de compras recibidas/completadas para costo promedio ponderado histórico
        purchase_lines = list(
            PurchaseDetail.objects.select_related("purchase")
            .filter(
                purchase__company_id=company_id,
                purchase__is_active=True,
                purchase__status__in=[
                    Purchase.Status.RECEIVED,
                    Purchase.Status.COMPLETED,
                ],
                product_id__in=sold_product_ids,
            )
            .annotate(
                eff_date=Coalesce(
                    "purchase__issue_date",
                    TruncDate("purchase__created_at"),
                )
            )
            .order_by("eff_date", "purchase__created_at", "id_purchase_detail")
            .values("product_id", "quantity", "unit_price", "eff_date")
        )
        purchases_by_product: dict[int, list[dict]] = defaultdict(list)
        for pl in purchase_lines:
            purchases_by_product[pl["product_id"]].append(pl)

        # 3. Snapshots históricos del catálogo (`HistoricalProduct`) por producto
        hist_rows = list(
            Product.history.filter(
                company_id=company_id,
                id_product__in=sold_product_ids,
            )
            .order_by("id_product", "history_date")
            .values("id_product", "purchase_price", "history_date")
        )
        hist_by_product: dict[int, list[dict]] = defaultdict(list)
        for hr in hist_rows:
            hist_by_product[hr["id_product"]].append(hr)

        def _resolve_historical_unit_cost(prod_id: int, s_dt) -> tuple[Decimal | None, str]:
            s_date = timezone.localtime(s_dt).date() if s_dt else timezone.localdate()
            p_rows = purchases_by_product.get(prod_id, [])
            tot_qty = Decimal("0.00")
            tot_val = Decimal("0.00")
            for pr in p_rows:
                if pr["eff_date"] and pr["eff_date"] <= s_date:
                    q = pr["quantity"] or Decimal("0.00")
                    up = pr["unit_price"] or Decimal("0.00")
                    if q > Decimal("0.00"):
                        tot_qty += q
                        tot_val += q * up
            if tot_qty > Decimal("0.00"):
                return _q2(tot_val / tot_qty), "HISTORICAL_PURCHASES_AVG"

            h_rows = hist_by_product.get(prod_id, [])
            matched_price = None
            for hr in h_rows:
                if hr["history_date"] <= s_dt:
                    matched_price = hr["purchase_price"]
            if matched_price is not None and matched_price > Decimal("0.00"):
                return _q2(matched_price), "HISTORICAL_CATALOG_SNAPSHOT"

            return None, "MISSING_HISTORICAL_COST"

        # Calcular participación de descuento cabecera por venta
        sale_subtotals: dict[int, Decimal] = defaultdict(lambda: Decimal("0.00"))
        for d in details:
            sale_subtotals[d.sale_id] += max(
                Decimal("0.00"), (d.subtotal or Decimal("0.00")) - (d.discount or Decimal("0.00"))
            )

        # Acumuladores globales y por agrupación
        groups: dict[str, dict[str, Any]] = {}
        total_units_sold = Decimal("0.00")
        total_returned_units = Decimal("0.00")
        total_gross_revenue = Decimal("0.00")
        total_discounts = Decimal("0.00")
        total_nc_adj = Decimal("0.00")
        total_nd_adj = Decimal("0.00")
        total_net_revenue = Decimal("0.00")
        total_cogs = Decimal("0.00")
        verified_cost_units = Decimal("0.00")
        estimated_cost_units = Decimal("0.00")
        missing_cost_units = Decimal("0.00")
        seen_sales_for_header_notes: set[int] = set()

        for d in details:
            sale = d.sale
            prod = d.product
            s_local_dt = timezone.localtime(sale.sale_date) if sale.sale_date else timezone.now()
            s_date_obj = s_local_dt.date()

            sold_qty = d.quantity or Decimal("0.00")
            line_gross = _q2(d.subtotal if d.subtotal is not None else sold_qty * d.unit_price)
            line_disc = d.discount or Decimal("0.00")

            # Prorratear descuento global de cabecera de venta si existe
            header_disc = Decimal("0.00")
            if (sale.discount or Decimal("0.00")) > Decimal("0.00"):
                denom = sale_subtotals.get(sale.id_sale) or Decimal("0.01")
                line_after_disc = max(Decimal("0.00"), line_gross - line_disc)
                header_disc = _q2(sale.discount * (line_after_disc / denom))

            effective_disc = _q2(line_disc + header_disc)
            ret_info = returned_map.get((sale.id_sale, d.product_id), {})
            ret_qty = min(sold_qty, ret_info.get("qty", Decimal("0.00")))
            net_qty = max(Decimal("0.00"), sold_qty - ret_qty)
            item_nc_amt = ret_info.get("net_amount", Decimal("0.00"))

            # Ajuste por NC/ND globales (concepto sin product_id) asignado una vez por venta
            header_nc_adj = Decimal("0.00")
            header_nd_adj = Decimal("0.00")
            if (
                sale.id_sale not in seen_sales_for_header_notes
                and product_id is None
                and category_id is None
            ):
                seen_sales_for_header_notes.add(sale.id_sale)
                header_nc_adj = sale_value_nc.get(sale.id_sale, Decimal("0.00"))
                header_nd_adj = sale_value_nd.get(sale.id_sale, Decimal("0.00"))

            net_rev = _q2(
                line_gross - effective_disc - item_nc_amt - header_nc_adj + header_nd_adj
            )

            unit_cost, cost_src = _resolve_historical_unit_cost(d.product_id, sale.sale_date)
            if unit_cost is not None:
                line_cost = _q2(unit_cost * net_qty)
                if cost_src == "HISTORICAL_PURCHASES_AVG":
                    verified_cost_units += net_qty
                else:
                    estimated_cost_units += net_qty
            else:
                line_cost = Decimal("0.00")
                missing_cost_units += net_qty

            total_units_sold += sold_qty
            total_returned_units += ret_qty
            total_gross_revenue += line_gross
            total_discounts += effective_disc
            total_nc_adj += item_nc_amt + header_nc_adj
            total_nd_adj += header_nd_adj
            total_net_revenue += net_rev
            total_cogs += line_cost

            if clean_group == "product":
                g_key = f"prod:{prod.pk}"
                g_label = prod.name
                g_meta = {"product_id": prod.pk, "product_code": prod.code, "category_name": prod.category.name if prod.category else ""}
            elif clean_group == "category":
                cat = prod.category
                g_key = f"cat:{cat.pk if cat else 0}"
                g_label = cat.name if cat else "Sin Categoría"
                g_meta = {"category_id": cat.pk if cat else None}
            elif clean_group == "day":
                g_key = str(s_date_obj)
                g_label = str(s_date_obj)
                g_meta = {"period": str(s_date_obj)}
            elif clean_group == "month":
                ym = s_date_obj.strftime("%Y-%m")
                g_key = ym
                g_label = ym
                g_meta = {"period": ym}
            else:
                g_key = f"sale:{sale.id_sale}"
                g_label = f"{sale.sale_number} - {_partner_name_from_sale(sale)}"
                g_meta = {
                    "sale_id": sale.id_sale,
                    "sale_number": sale.sale_number,
                    "sale_date": str(s_date_obj),
                }

            grp = groups.get(g_key)
            if grp is None:
                grp = {
                    "key": g_key,
                    "label": g_label,
                    **g_meta,
                    "units_sold": Decimal("0.00"),
                    "returned_units": Decimal("0.00"),
                    "net_units_sold": Decimal("0.00"),
                    "gross_revenue": Decimal("0.00"),
                    "discounts": Decimal("0.00"),
                    "net_revenue": Decimal("0.00"),
                    "cost": Decimal("0.00"),
                    "verified_units": Decimal("0.00"),
                    "non_verified_units": Decimal("0.00"),
                    "_cost_sources": set(),
                    "_sales": set(),
                }
                groups[g_key] = grp

            grp["units_sold"] += sold_qty
            grp["returned_units"] += ret_qty
            grp["net_units_sold"] += net_qty
            grp["gross_revenue"] += line_gross
            grp["discounts"] += effective_disc
            grp["net_revenue"] += net_rev
            grp["cost"] += line_cost
            grp["_cost_sources"].add(cost_src)
            grp["_sales"].add(sale.id_sale)
            if cost_src == "HISTORICAL_PURCHASES_AVG":
                grp["verified_units"] += net_qty
            else:
                grp["non_verified_units"] += net_qty

        rows = []
        for grp in groups.values():
            net_rev = _q2(grp["net_revenue"])
            cost = _q2(grp["cost"])
            gross_profit = _q2(net_rev - cost)
            margin_pct = (
                _q2((gross_profit / net_rev) * Decimal("100"))
                if net_rev > Decimal("0.00")
                else Decimal("0.00")
            )
            sources = sorted(grp.pop("_cost_sources"))
            sales_cnt = len(grp.pop("_sales"))
            row_definitive = grp["non_verified_units"] == Decimal("0.00")
            rows.append(
                {
                    **{k: v for k, v in grp.items() if k not in ("units_sold", "returned_units", "net_units_sold", "gross_revenue", "discounts", "net_revenue", "cost", "verified_units", "non_verified_units")},
                    "sales_count": sales_cnt,
                    "units_sold": str(_q2(grp["units_sold"])),
                    "returned_units": str(_q2(grp["returned_units"])),
                    "net_units_sold": str(_q2(grp["net_units_sold"])),
                    "gross_revenue": str(_q2(grp["gross_revenue"])),
                    "discounts": str(_q2(grp["discounts"])),
                    "net_revenue": str(net_rev),
                    "cost": str(cost),
                    "gross_profit": str(gross_profit),
                    "margin_percent": str(margin_pct),
                    "cost_sources": sources,
                    "is_cost_definitive": row_definitive,
                }
            )

        if clean_group in ("day", "month"):
            rows.sort(key=lambda r: r["label"])
        else:
            rows.sort(key=lambda r: Decimal(r["gross_profit"]), reverse=True)

        total_net_rev = _q2(total_net_revenue)
        total_cogs_q = _q2(total_cogs)
        total_profit = _q2(total_net_rev - total_cogs_q)
        total_margin = (
            _q2((total_profit / total_net_rev) * Decimal("100"))
            if total_net_rev > Decimal("0.00")
            else Decimal("0.00")
        )
        net_units = _q2(total_units_sold - total_returned_units)

        is_definitive = (
            estimated_cost_units == Decimal("0.00")
            and missing_cost_units == Decimal("0.00")
        )
        warnings = []
        if missing_cost_units > Decimal("0.00"):
            warnings.append(
                f"Existen {missing_cost_units} unidades vendidas sin costo histórico registrado "
                "(ni en compras recibidas ni en historial de precios). Su costo se muestra en $0.00 "
                "para no inventar costos históricos; la rentabilidad NO es definitiva."
            )
        if estimated_cost_units > Decimal("0.00"):
            warnings.append(
                f"Existen {estimated_cost_units} unidades valoradas con snapshot histórico de catálogo "
                "(sin compra recibida previa registrada). Valide los costos iniciales con su contador "
                "antes de emitir estados financieros definitivos."
            )
        if is_definitive and net_units > Decimal("0.00"):
            warnings.append(
                "Costeo calculado por promedio ponderado histórico de compras recibidas hasta la fecha "
                "de cada venta (sin costo FIFO por lote ni registro de fletes/aranceles en inventario)."
            )

        return {
            "filters": {
                "date_from": str(date_from) if date_from else None,
                "date_to": str(date_to) if date_to else None,
                "product_id": product_id,
                "category_id": category_id,
                "group_by": clean_group,
            },
            "summary": {
                "sales_count": len(sale_ids),
                "units_sold": str(_q2(total_units_sold)),
                "returned_units": str(_q2(total_returned_units)),
                "net_units_sold": str(net_units),
                "gross_revenue": str(_q2(total_gross_revenue)),
                "discounts": str(_q2(total_discounts)),
                "credit_notes_adjustment": str(_q2(total_nc_adj)),
                "debit_notes_adjustment": str(_q2(total_nd_adj)),
                "net_revenue": str(total_net_rev),
                "cost": str(total_cogs_q),
                "gross_profit": str(total_profit),
                "margin_percent": str(total_margin),
                "verified_cost_units": str(_q2(verified_cost_units)),
                "estimated_cost_units": str(_q2(estimated_cost_units)),
                "missing_cost_units": str(_q2(missing_cost_units)),
            },
            "data_quality": {
                "is_definitive": is_definitive,
                "cost_valuation_method": "HISTORICAL_WEIGHTED_AVERAGE_PURCHASES",
                "warnings": warnings,
            },
            "rows": rows,
        }

    @staticmethod
    def _empty_report(*, group_by: str, date_from: date | None, date_to: date | None) -> dict[str, Any]:
        return {
            "filters": {
                "date_from": str(date_from) if date_from else None,
                "date_to": str(date_to) if date_to else None,
                "product_id": None,
                "category_id": None,
                "group_by": group_by,
            },
            "summary": {
                "sales_count": 0,
                "units_sold": "0.00",
                "returned_units": "0.00",
                "net_units_sold": "0.00",
                "gross_revenue": "0.00",
                "discounts": "0.00",
                "credit_notes_adjustment": "0.00",
                "debit_notes_adjustment": "0.00",
                "net_revenue": "0.00",
                "cost": "0.00",
                "gross_profit": "0.00",
                "margin_percent": "0.00",
                "verified_cost_units": "0.00",
                "estimated_cost_units": "0.00",
                "missing_cost_units": "0.00",
            },
            "data_quality": {
                "is_definitive": True,
                "cost_valuation_method": "HISTORICAL_WEIGHTED_AVERAGE_PURCHASES",
                "warnings": ["No se encontraron ventas completadas en el período y filtros seleccionados."],
            },
            "rows": [],
        }


class VatReportSelector:
    """
    Selector de IVA Generado vs IVA Descontable (Fase 3.2).

    Analiza documentos emitidos (ISSUED), excluye borradores/anulados, aplica signo
    fiscal real a Notas Crédito y Notas Débito de ventas/compras y detecta vacíos
    fiscales estructurales (compras sin discriminación nativa de IVA o ventas POS sin factura).
    """

    @classmethod
    def get_vat_report(
        cls,
        *,
        company_id: int | None,
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> dict[str, Any]:
        if company_id is None:
            return cls._empty_report(date_from=date_from, date_to=date_to)

        tax_cfg = CompanyParameterService.get_company_settings_bundle(
            company_id, ("TAX_ENABLED", "TAX_NAME", "DEFAULT_TAX_RATE")
        )

        inv_qs = (
            Invoice.objects.select_related(
                "sale",
                "sale__customer",
                "purchase",
                "purchase__supplier",
                "origin_invoice",
            )
            .filter(company_id=company_id, is_active=True)
            .annotate(
                effective_date=Coalesce("issue_date", TruncDate("created_at"))
            )
            .order_by("effective_date", "id")
        )
        if date_from is not None:
            inv_qs = inv_qs.filter(effective_date__gte=date_from)
        if date_to is not None:
            inv_qs = inv_qs.filter(effective_date__lte=date_to)

        all_invoices = list(inv_qs)

        sales_vat_gross = Decimal("0.00")
        sales_nc_vat = Decimal("0.00")
        sales_nd_vat = Decimal("0.00")
        sales_taxable_base = Decimal("0.00")

        purchases_vat_gross = Decimal("0.00")
        purchases_nc_vat = Decimal("0.00")
        purchases_nd_vat = Decimal("0.00")
        purchases_taxable_base = Decimal("0.00")

        excluded_drafts = 0
        excluded_cancelled = 0
        zero_tax_purchases_count = 0
        documents = []

        for inv in all_invoices:
            if inv.status == Invoice.Status.DRAFT:
                excluded_drafts += 1
                continue
            if inv.status == Invoice.Status.CANCELLED:
                excluded_cancelled += 1
                continue

            if inv.sale is not None and (
                not inv.sale.is_active or inv.sale.status != Sale.SaleStatus.COMPLETED
            ):
                excluded_cancelled += 1
                continue
            if inv.purchase is not None and (
                not inv.purchase.is_active
                or inv.purchase.status in (Purchase.Status.DRAFT, Purchase.Status.CANCELLED)
            ):
                excluded_cancelled += 1
                continue

            tax_val = _q2(inv.tax)
            net_base = max(Decimal("0.00"), _q2((inv.subtotal or Decimal("0.00")) - (inv.discount or Decimal("0.00"))))
            eff_date = getattr(inv, "effective_date", None) or inv.issue_date

            is_sale_side = inv.sale_id is not None
            partner_name = (
                _partner_name_from_sale(inv.sale)
                if is_sale_side
                else _partner_name_from_purchase(inv.purchase)
            )

            vat_category = "GENERATED" if is_sale_side else "DEDUCTIBLE"
            sign = Decimal("1.00")

            if inv.document_type in (
                Invoice.DocumentType.SALE_INVOICE,
                Invoice.DocumentType.POS_TICKET,
            ):
                sales_vat_gross += tax_val
                sales_taxable_base += net_base
            elif inv.document_type == Invoice.DocumentType.PURCHASE_INVOICE:
                purchases_vat_gross += tax_val
                purchases_taxable_base += net_base
                if tax_val == Decimal("0.00") and (inv.total or Decimal("0.00")) > Decimal("0.00"):
                    zero_tax_purchases_count += 1
            elif inv.document_type == Invoice.DocumentType.CREDIT_NOTE:
                sign = Decimal("-1.00")
                if is_sale_side:
                    sales_nc_vat += tax_val
                    sales_taxable_base = max(Decimal("0.00"), sales_taxable_base - net_base)
                else:
                    purchases_nc_vat += tax_val
                    purchases_taxable_base = max(Decimal("0.00"), purchases_taxable_base - net_base)
            elif inv.document_type == Invoice.DocumentType.DEBIT_NOTE:
                if is_sale_side:
                    sales_nd_vat += tax_val
                    sales_taxable_base += net_base
                else:
                    purchases_nd_vat += tax_val
                    purchases_taxable_base += net_base

            vat_effect = _q2(tax_val * sign)
            documents.append(
                {
                    "id": inv.id,
                    "invoice_number": inv.invoice_number,
                    "document_type": inv.document_type,
                    "issue_date": str(eff_date) if eff_date else None,
                    "partner_name": partner_name,
                    "origin_invoice_number": (
                        inv.origin_invoice.invoice_number if inv.origin_invoice else ""
                    ),
                    "vat_category": vat_category,
                    "subtotal": str(_q2(inv.subtotal)),
                    "discount": str(_q2(inv.discount)),
                    "tax": str(tax_val),
                    "vat_effect": str(vat_effect),
                    "total": str(_q2(inv.total)),
                }
            )

        # Verificar ventas completadas con tax > 0 que NO tienen factura/ticket emitido
        uninvoiced_sales_qs = Sale.objects.filter(
            company_id=company_id,
            status=Sale.SaleStatus.COMPLETED,
            is_active=True,
            tax__gt=Decimal("0.00"),
        ).exclude(
            invoices__is_active=True,
            invoices__status=Invoice.Status.ISSUED,
            invoices__document_type__in=[
                Invoice.DocumentType.SALE_INVOICE,
                Invoice.DocumentType.POS_TICKET,
            ],
        )
        if date_from is not None:
            uninvoiced_sales_qs = uninvoiced_sales_qs.filter(sale_date__date__gte=date_from)
        if date_to is not None:
            uninvoiced_sales_qs = uninvoiced_sales_qs.filter(sale_date__date__lte=date_to)
        uninvoiced_agg = uninvoiced_sales_qs.aggregate(total_tax=Sum("tax"))
        uninvoiced_sales_tax = _q2(uninvoiced_agg["total_tax"] or Decimal("0.00"))
        uninvoiced_sales_count = uninvoiced_sales_qs.count()

        net_generated_vat = _q2(sales_vat_gross - sales_nc_vat + sales_nd_vat)
        net_deductible_vat = _q2(purchases_vat_gross - purchases_nc_vat + purchases_nd_vat)
        net_vat_difference = _q2(net_generated_vat - net_deductible_vat)

        if net_vat_difference > Decimal("0.00"):
            balance_direction = "PAYABLE"
        elif net_vat_difference < Decimal("0.00"):
            balance_direction = "CREDIT_IN_FAVOR"
        else:
            balance_direction = "BALANCED"

        warnings = [
            "Requiere validación de contador público para declaración DIAN: el sistema no discrimina tarifas por producto (19%, 5%, exento, excluido) ni régimen tributario del tercero."
        ]
        is_definitive = False
        if zero_tax_purchases_count > 0:
            warnings.append(
                f"Se detectaron {zero_tax_purchases_count} factura(s) de compra con IVA=$0.00. "
                "Las órdenes de compra no registran IVA discriminado automáticamente en Purchase/PurchaseDetail."
            )
        if uninvoiced_sales_count > 0:
            warnings.append(
                f"Existen {uninvoiced_sales_count} venta(s) completada(s) sin documento emitido en facturas con IVA registrado por ${uninvoiced_sales_tax} (no sumadas para evitar inconsistencia documental)."
            )

        return {
            "filters": {
                "date_from": str(date_from) if date_from else None,
                "date_to": str(date_to) if date_to else None,
            },
            "tax_configuration": {
                "tax_enabled": bool(tax_cfg.get("TAX_ENABLED", True)),
                "tax_name": str(tax_cfg.get("TAX_NAME") or "IVA"),
                "default_tax_rate": str(tax_cfg.get("DEFAULT_TAX_RATE") or "0.19"),
            },
            "summary": {
                "generated_vat_gross": str(_q2(sales_vat_gross)),
                "generated_vat_credit_notes": str(_q2(sales_nc_vat)),
                "generated_vat_debit_notes": str(_q2(sales_nd_vat)),
                "generated_vat_net": str(net_generated_vat),
                "sales_taxable_base": str(_q2(sales_taxable_base)),
                "deductible_vat_gross": str(_q2(purchases_vat_gross)),
                "deductible_vat_credit_notes": str(_q2(purchases_nc_vat)),
                "deductible_vat_debit_notes": str(_q2(purchases_nd_vat)),
                "deductible_vat_net": str(net_deductible_vat),
                "purchases_taxable_base": str(_q2(purchases_taxable_base)),
                "vat_difference": str(net_vat_difference),
                "balance_direction": balance_direction,
                "documents_count": len(documents),
                "excluded_drafts_count": excluded_drafts,
                "excluded_cancelled_count": excluded_cancelled,
                "zero_tax_purchases_count": zero_tax_purchases_count,
                "uninvoiced_sales_count": uninvoiced_sales_count,
                "uninvoiced_sales_tax": str(uninvoiced_sales_tax),
            },
            "fiscal_criteria": {
                "is_definitive": is_definitive,
                "warnings": warnings,
            },
            "documents": documents,
        }

    @staticmethod
    def _empty_report(*, date_from: date | None, date_to: date | None) -> dict[str, Any]:
        return {
            "filters": {
                "date_from": str(date_from) if date_from else None,
                "date_to": str(date_to) if date_to else None,
            },
            "tax_configuration": {},
            "summary": {
                "generated_vat_gross": "0.00",
                "generated_vat_credit_notes": "0.00",
                "generated_vat_debit_notes": "0.00",
                "generated_vat_net": "0.00",
                "sales_taxable_base": "0.00",
                "deductible_vat_gross": "0.00",
                "deductible_vat_credit_notes": "0.00",
                "deductible_vat_debit_notes": "0.00",
                "deductible_vat_net": "0.00",
                "purchases_taxable_base": "0.00",
                "vat_difference": "0.00",
                "balance_direction": "BALANCED",
                "documents_count": 0,
                "excluded_drafts_count": 0,
                "excluded_cancelled_count": 0,
                "zero_tax_purchases_count": 0,
                "uninvoiced_sales_count": 0,
                "uninvoiced_sales_tax": "0.00",
            },
            "fiscal_criteria": {"is_definitive": False, "warnings": []},
            "documents": [],
        }


class CashFlowReportSelector:
    """
    Selector de Flujo de Caja Real (Fase 3.3).

    Principios:
    - Basado estrictamente en `FinancialMovement` reales completados (nunca suma
      ventas devengadas + sus pagos posteriores como doble ingreso).
    - Distingue operaciones devengadas (ventas/compras causadas) vs flujo efectivo real.
    - Separa transferencias internas entre cuentas de la misma empresa para que el
      flujo neto consolidado no se infle artificialmente.
    - Verifica consistencia matemática entre `initial_balance + movimientos == current_balance`.
    """

    VALID_GROUP_BY = ("day", "week", "month")

    @staticmethod
    def _period_key(d: date, group_by: str) -> str:
        if group_by == "month":
            return d.strftime("%Y-%m")
        if group_by == "week":
            monday = d - timedelta(days=d.weekday())
            return str(monday)
        return str(d)

    @classmethod
    def get_cash_flow_report(
        cls,
        *,
        company_id: int | None,
        date_from: date | None = None,
        date_to: date | None = None,
        group_by: str = "day",
        account_id: int | None = None,
        payment_method: str | None = None,
        include_transfers: bool = False,
    ) -> dict[str, Any]:
        today = timezone.localdate()
        eff_from = date_from or today.replace(day=1)
        eff_to = date_to or today
        clean_group = (group_by or "day").strip().lower()
        if clean_group not in cls.VALID_GROUP_BY:
            clean_group = "day"

        if company_id is None:
            return {
                "filters": {
                    "date_from": str(eff_from),
                    "date_to": str(eff_to),
                    "group_by": clean_group,
                    "account_id": account_id,
                    "payment_method": payment_method,
                    "include_transfers": include_transfers,
                },
                "summary": {
                    "opening_balance": "0.00",
                    "inflows": "0.00",
                    "outflows": "0.00",
                    "net_cash_flow": "0.00",
                    "closing_balance": "0.00",
                    "internal_transfers_volume": "0.00",
                },
                "balance_consistency": {
                    "expected_current_balance": "0.00",
                    "actual_current_balance": "0.00",
                    "difference": "0.00",
                    "is_consistent": True,
                },
                "accrual_vs_cash": {
                    "accrued_sales_net": "0.00",
                    "collected_sales_cash": "0.00",
                    "accrued_purchases_net": "0.00",
                    "paid_purchases_cash": "0.00",
                },
                "periods": [],
                "by_account": [],
                "by_payment_method": [],
            }

        accounts_qs = FinancialAccount.objects.filter(
            company_id=company_id, is_active=True
        ).order_by("id_financial_account")
        if account_id is not None:
            accounts_qs = accounts_qs.filter(pk=account_id)
        accounts = list(accounts_qs)
        account_ids = [a.id_financial_account for a in accounts]

        base_movs_qs = FinancialMovement.objects.select_related("account").filter(
            account_id__in=account_ids,
            account__company_id=company_id,
            status=FinancialMovement.MovementStatus.COMPLETED,
            is_active=True,
        )
        if payment_method:
            base_movs_qs = base_movs_qs.filter(payment_method=payment_method)

        # 1. Consistencia global de saldos históricos (todas las fechas)
        all_mov_aggs = (
            FinancialMovement.objects.filter(
                account_id__in=account_ids,
                account__company_id=company_id,
                status=FinancialMovement.MovementStatus.COMPLETED,
                is_active=True,
            )
            .values("account_id", "movement_type")
            .annotate(total=Sum("amount"))
        )
        all_in_by_acc: dict[int, Decimal] = defaultdict(lambda: Decimal("0.00"))
        all_out_by_acc: dict[int, Decimal] = defaultdict(lambda: Decimal("0.00"))
        for row in all_mov_aggs:
            if row["movement_type"] == FinancialMovement.MovementType.INFLOW:
                all_in_by_acc[row["account_id"]] += row["total"] or Decimal("0.00")
            else:
                all_out_by_acc[row["account_id"]] += row["total"] or Decimal("0.00")

        expected_current = sum(
            (
                (a.initial_balance or Decimal("0.00"))
                + all_in_by_acc[a.id_financial_account]
                - all_out_by_acc[a.id_financial_account]
                for a in accounts
            ),
            Decimal("0.00"),
        )
        actual_current = sum(
            ((a.current_balance or Decimal("0.00")) for a in accounts),
            Decimal("0.00"),
        )
        balance_diff = _q2(actual_current - expected_current)

        # 2. Saldo inicial al inicio del rango (`movement_date < eff_from`)
        prior_aggs = (
            base_movs_qs.filter(movement_date__lt=eff_from)
            .values("account_id", "movement_type")
            .annotate(total=Sum("amount"))
        )
        prior_in_by_acc: dict[int, Decimal] = defaultdict(lambda: Decimal("0.00"))
        prior_out_by_acc: dict[int, Decimal] = defaultdict(lambda: Decimal("0.00"))
        for row in prior_aggs:
            if row["movement_type"] == FinancialMovement.MovementType.INFLOW:
                prior_in_by_acc[row["account_id"]] += row["total"] or Decimal("0.00")
            else:
                prior_out_by_acc[row["account_id"]] += row["total"] or Decimal("0.00")

        opening_by_acc = {
            a.id_financial_account: _q2(
                (a.initial_balance or Decimal("0.00"))
                + prior_in_by_acc[a.id_financial_account]
                - prior_out_by_acc[a.id_financial_account]
            )
            for a in accounts
        }
        total_opening_balance = _q2(sum(opening_by_acc.values(), Decimal("0.00")))

        # 3. Movimientos del período `[eff_from, eff_to]`
        period_movs = list(
            base_movs_qs.filter(
                movement_date__gte=eff_from, movement_date__lte=eff_to
            ).order_by("movement_date", "id_financial_movement")
        )

        treat_transfers_as_operational = bool(include_transfers or account_id is not None)

        period_buckets: dict[str, dict[str, Any]] = {}
        acc_totals: dict[int, dict[str, Decimal]] = {
            a.id_financial_account: {"inflows": Decimal("0.00"), "outflows": Decimal("0.00")}
            for a in accounts
        }
        method_totals: dict[str, dict[str, Any]] = {}

        total_inflows = Decimal("0.00")
        total_outflows = Decimal("0.00")
        internal_transfers_volume = Decimal("0.00")
        collected_sales_cash = Decimal("0.00")
        paid_purchases_cash = Decimal("0.00")

        for mov in period_movs:
            amt = _q2(mov.amount)
            is_transfer = mov.origin_type == FinancialMovement.OriginType.TRANSFER
            is_inflow = mov.movement_type == FinancialMovement.MovementType.INFLOW

            # Por cuenta siempre reflejamos los movimientos reales de esa cuenta
            acc_bucket = acc_totals.get(mov.account_id)
            if acc_bucket is not None:
                if is_inflow:
                    acc_bucket["inflows"] += amt
                else:
                    acc_bucket["outflows"] += amt

            if is_transfer and not treat_transfers_as_operational:
                if is_inflow:
                    internal_transfers_volume += amt
                continue

            if is_inflow:
                total_inflows += amt
                if mov.origin_type == FinancialMovement.OriginType.SALE:
                    collected_sales_cash += amt
            else:
                total_outflows += amt
                if mov.origin_type == FinancialMovement.OriginType.PURCHASE:
                    paid_purchases_cash += amt

            p_key = cls._period_key(mov.movement_date, clean_group)
            pb = period_buckets.setdefault(
                p_key,
                {
                    "period": p_key,
                    "inflows": Decimal("0.00"),
                    "outflows": Decimal("0.00"),
                    "movements_count": 0,
                },
            )
            if is_inflow:
                pb["inflows"] += amt
            else:
                pb["outflows"] += amt
            pb["movements_count"] += 1

            pm_key = mov.payment_method or "OTHER"
            pmb = method_totals.setdefault(
                pm_key,
                {
                    "payment_method": pm_key,
                    "payment_method_display": mov.get_payment_method_display(),
                    "inflows": Decimal("0.00"),
                    "outflows": Decimal("0.00"),
                    "movements_count": 0,
                },
            )
            if is_inflow:
                pmb["inflows"] += amt
            else:
                pmb["outflows"] += amt
            pmb["movements_count"] += 1

        periods_out = []
        running_bal = total_opening_balance
        for p_key in sorted(period_buckets.keys()):
            pb = period_buckets[p_key]
            in_q = _q2(pb["inflows"])
            out_q = _q2(pb["outflows"])
            net_q = _q2(in_q - out_q)
            open_q = running_bal
            close_q = _q2(open_q + net_q)
            running_bal = close_q
            periods_out.append(
                {
                    "period": p_key,
                    "opening_balance": str(open_q),
                    "inflows": str(in_q),
                    "outflows": str(out_q),
                    "net_flow": str(net_q),
                    "closing_balance": str(close_q),
                    "movements_count": pb["movements_count"],
                }
            )

        by_account_out = []
        for a in accounts:
            aid = a.id_financial_account
            open_a = opening_by_acc[aid]
            in_a = _q2(acc_totals[aid]["inflows"])
            out_a = _q2(acc_totals[aid]["outflows"])
            net_a = _q2(in_a - out_a)
            close_a = _q2(open_a + net_a)
            by_account_out.append(
                {
                    "account_id": aid,
                    "name": a.name,
                    "account_type": a.account_type,
                    "currency": a.currency,
                    "opening_balance": str(open_a),
                    "inflows": str(in_a),
                    "outflows": str(out_a),
                    "net_flow": str(net_a),
                    "closing_balance": str(close_a),
                    "current_balance": str(_q2(a.current_balance)),
                }
            )

        by_method_out = []
        for pmb in method_totals.values():
            in_m = _q2(pmb["inflows"])
            out_m = _q2(pmb["outflows"])
            by_method_out.append(
                {
                    "payment_method": pmb["payment_method"],
                    "payment_method_display": pmb["payment_method_display"],
                    "inflows": str(in_m),
                    "outflows": str(out_m),
                    "net_flow": str(_q2(in_m - out_m)),
                    "movements_count": pmb["movements_count"],
                }
            )
        by_method_out.sort(key=lambda r: Decimal(r["inflows"]) + Decimal(r["outflows"]), reverse=True)

        # 4. Devengado vs Cobrado/Pagado en el mismo período (separado de flujo real)
        accrued_sales_gross = (
            Sale.objects.filter(
                company_id=company_id,
                status=Sale.SaleStatus.COMPLETED,
                is_active=True,
                sale_date__date__gte=eff_from,
                sale_date__date__lte=eff_to,
            ).aggregate(t=Sum("total"))["t"]
            or Decimal("0.00")
        )
        sales_nc = (
            Invoice.objects.filter(
                company_id=company_id,
                sale__isnull=False,
                document_type=Invoice.DocumentType.CREDIT_NOTE,
                status=Invoice.Status.ISSUED,
                is_active=True,
            )
            .annotate(eff_d=Coalesce("issue_date", TruncDate("created_at")))
            .filter(eff_d__gte=eff_from, eff_d__lte=eff_to)
            .aggregate(t=Sum("total"))["t"]
            or Decimal("0.00")
        )
        sales_nd = (
            Invoice.objects.filter(
                company_id=company_id,
                sale__isnull=False,
                document_type=Invoice.DocumentType.DEBIT_NOTE,
                status=Invoice.Status.ISSUED,
                is_active=True,
            )
            .annotate(eff_d=Coalesce("issue_date", TruncDate("created_at")))
            .filter(eff_d__gte=eff_from, eff_d__lte=eff_to)
            .aggregate(t=Sum("total"))["t"]
            or Decimal("0.00")
        )
        accrued_sales_net = _q2(max(Decimal("0.00"), accrued_sales_gross - sales_nc + sales_nd))

        accrued_purchases_gross = (
            Purchase.objects.filter(
                company_id=company_id,
                is_active=True,
                status__in=[
                    Purchase.Status.PENDING,
                    Purchase.Status.RECEIVED,
                    Purchase.Status.COMPLETED,
                ],
            )
            .annotate(eff_d=Coalesce("issue_date", TruncDate("created_at")))
            .filter(eff_d__gte=eff_from, eff_d__lte=eff_to)
            .aggregate(t=Sum("total"))["t"]
            or Decimal("0.00")
        )
        pur_nc = (
            Invoice.objects.filter(
                company_id=company_id,
                purchase__isnull=False,
                document_type=Invoice.DocumentType.CREDIT_NOTE,
                status=Invoice.Status.ISSUED,
                is_active=True,
            )
            .annotate(eff_d=Coalesce("issue_date", TruncDate("created_at")))
            .filter(eff_d__gte=eff_from, eff_d__lte=eff_to)
            .aggregate(t=Sum("total"))["t"]
            or Decimal("0.00")
        )
        pur_nd = (
            Invoice.objects.filter(
                company_id=company_id,
                purchase__isnull=False,
                document_type=Invoice.DocumentType.DEBIT_NOTE,
                status=Invoice.Status.ISSUED,
                is_active=True,
            )
            .annotate(eff_d=Coalesce("issue_date", TruncDate("created_at")))
            .filter(eff_d__gte=eff_from, eff_d__lte=eff_to)
            .aggregate(t=Sum("total"))["t"]
            or Decimal("0.00")
        )
        accrued_purchases_net = _q2(max(Decimal("0.00"), accrued_purchases_gross - pur_nc + pur_nd))

        net_cash_flow = _q2(total_inflows - total_outflows)
        closing_balance = _q2(total_opening_balance + net_cash_flow)

        return {
            "filters": {
                "date_from": str(eff_from),
                "date_to": str(eff_to),
                "group_by": clean_group,
                "account_id": account_id,
                "payment_method": payment_method,
                "include_transfers": include_transfers,
            },
            "summary": {
                "opening_balance": str(total_opening_balance),
                "inflows": str(_q2(total_inflows)),
                "outflows": str(_q2(total_outflows)),
                "net_cash_flow": str(net_cash_flow),
                "closing_balance": str(closing_balance),
                "internal_transfers_volume": str(_q2(internal_transfers_volume)),
            },
            "balance_consistency": {
                "expected_current_balance": str(_q2(expected_current)),
                "actual_current_balance": str(_q2(actual_current)),
                "difference": str(balance_diff),
                "is_consistent": balance_diff == Decimal("0.00"),
            },
            "accrual_vs_cash": {
                "accrued_sales_net": str(accrued_sales_net),
                "collected_sales_cash": str(_q2(collected_sales_cash)),
                "accrued_purchases_net": str(accrued_purchases_net),
                "paid_purchases_cash": str(_q2(paid_purchases_cash)),
            },
            "periods": periods_out,
            "by_account": by_account_out,
            "by_payment_method": by_method_out,
        }

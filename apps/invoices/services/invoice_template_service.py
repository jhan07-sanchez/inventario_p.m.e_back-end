import html
import re
from typing import Optional

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import transaction

from apps.core.services.base_service import BaseService
from apps.invoices.dto.invoice_template_dto import (
    InvoiceTemplateCreateDTO,
    InvoiceTemplateUpdateDTO,
)
from apps.invoices.models import InvoiceTemplate


class InvoiceTemplateService(BaseService[InvoiceTemplate]):
    """
    Servicio encargado de la lógica de plantillas de facturas.
    """

    ALLOWED_TEMPLATE_VARIABLES = {
        # Company variables
        "company_name",
        "company_trade_name",
        "company_tax_id",
        "company_phone",
        "company_address",
        "company_email",
        "company_city",
        "company_website",
        "company_receipt_footer",
        "company_logo",
        # Configuration / system variables
        "system_name",
        "tax_name",
        "tax_rate_percent",
        "invoice_notes",
        "invoice_footer",
        # Document variables
        "document_number",
        "document_date",
        "document_type_label",
        "customer_name",
        "customer_document",
        "customer_address",
        "customer_phone",
        "sale_number",
        "origin_invoice_number",
        "adjustment_reason",
        "note_concept_label",
        "dian_notice",
        "payment_method",
        "notes",
        "subtotal",
        "discount",
        "tax",
        "total",
        "amount_received",
        "change_amount",
        # Loop tags
        "#items",
        "/items",
        # Item variables
        "item_name",
        "product_name",
        "item_quantity",
        "quantity",
        "item_price",
        "unit_price",
        "price",
        "item_subtotal",
    }

    DANGEROUS_PATTERNS = [
        re.compile(r"<\s*script\b", re.IGNORECASE),
        re.compile(r"<\s*/\s*script\b", re.IGNORECASE),
        re.compile(r"<\s*iframe\b", re.IGNORECASE),
        re.compile(r"<\s*object\b", re.IGNORECASE),
        re.compile(r"<\s*embed\b", re.IGNORECASE),
        re.compile(r"<\s*applet\b", re.IGNORECASE),
        re.compile(r"<\s*svg\b", re.IGNORECASE),
        re.compile(r"<\s*style\b", re.IGNORECASE),
        re.compile(r"\bon[a-zA-Z]+\s*=", re.IGNORECASE),
        re.compile(r"javascript\s*:", re.IGNORECASE),
        re.compile(r"vbscript\s*:", re.IGNORECASE),
        re.compile(r"data\s*:\s*text/html", re.IGNORECASE),
        re.compile(r"\bsrcdoc\s*=", re.IGNORECASE),
        re.compile(r"\bformaction\s*=", re.IGNORECASE),
    ]

    def __init__(self):
        super().__init__(InvoiceTemplate)

    @classmethod
    def validate_content_security(cls, content: Optional[str]) -> None:
        """
        Valida que el contenido HTML de la plantilla no incluya scripts ejecutables
        ni elementos maliciosos.
        """
        if not content:
            return

        for pattern in cls.DANGEROUS_PATTERNS:
            if pattern.search(content):
                raise ValidationError(
                    "El contenido de la plantilla contiene código ejecutable o etiquetas no permitidas "
                    "(scripts, iframes, manejadores de eventos o javascript:)."
                )

    @classmethod
    def validate_placeholders(cls, *contents: Optional[str]) -> None:
        """
        Valida que los marcadores de posición {{ variable }} y bucles {{#items}}
        sean válidos y estén balanceados.
        """
        for content in contents:
            if not content:
                continue

            open_loops = len(re.findall(r"\{\{#items\}\}", content))
            close_loops = len(re.findall(r"\{\{/items\}\}", content))
            if open_loops != close_loops:
                raise ValidationError(
                    f"Las etiquetas de bucle de ítems ({{{{#items}}}} y {{{{/items}}}}) no están balanceadas "
                    f"({open_loops} abiertas vs {close_loops} cerradas)."
                )

            matches = re.findall(r"\{\{\s*([#\/]?[a-zA-Z0-9_]+)\s*\}\}", content)
            for var in matches:
                clean_var = var.strip()
                if clean_var not in cls.ALLOWED_TEMPLATE_VARIABLES:
                    raise ValidationError(
                        f"Variable no permitida o desconocida en la plantilla: '{{{{ {clean_var} }}}}'. "
                        f"Consulte el catálogo de variables permitidas para plantillas."
                    )

    @classmethod
    def get_variables_catalog(cls) -> list[dict]:
        """Retorna el catálogo agrupado de variables seguras disponibles para plantillas."""
        return [
            {
                "group": "Empresa",
                "variables": [
                    {"token": "{{company_logo}}", "label": "Logotipo de la empresa"},
                    {"token": "{{company_name}}", "label": "Razón social"},
                    {"token": "{{company_trade_name}}", "label": "Nombre comercial"},
                    {
                        "token": "{{company_tax_id}}",
                        "label": "NIT / Identificación fiscal",
                    },
                    {"token": "{{company_address}}", "label": "Dirección"},
                    {"token": "{{company_city}}", "label": "Ciudad"},
                    {"token": "{{company_phone}}", "label": "Teléfono"},
                    {"token": "{{company_email}}", "label": "Correo electrónico"},
                    {"token": "{{company_website}}", "label": "Sitio web"},
                    {
                        "token": "{{company_receipt_footer}}",
                        "label": "Pie de ticket empresa",
                    },
                    {"token": "{{system_name}}", "label": "Nombre del sistema"},
                ],
            },
            {
                "group": "Documento y Cliente",
                "variables": [
                    {"token": "{{document_type_label}}", "label": "Tipo de documento"},
                    {"token": "{{document_number}}", "label": "Número de documento"},
                    {"token": "{{document_date}}", "label": "Fecha de emisión"},
                    {"token": "{{sale_number}}", "label": "Número de venta"},
                    {"token": "{{origin_invoice_number}}", "label": "Factura de origen (NC/ND)"},
                    {"token": "{{note_concept_label}}", "label": "Concepto de ajuste (NC/ND)"},
                    {"token": "{{adjustment_reason}}", "label": "Motivo del ajuste (NC/ND)"},
                    {"token": "{{dian_notice}}", "label": "Aviso fiscal / DIAN"},
                    {"token": "{{payment_method}}", "label": "Método de pago"},
                    {"token": "{{customer_name}}", "label": "Nombre del cliente"},
                    {
                        "token": "{{customer_document}}",
                        "label": "Documento del cliente",
                    },
                    {"token": "{{customer_address}}", "label": "Dirección del cliente"},
                    {"token": "{{customer_phone}}", "label": "Teléfono del cliente"},
                    {"token": "{{notes}}", "label": "Observaciones del documento"},
                ],
            },
            {
                "group": "Totales e Impuestos",
                "variables": [
                    {"token": "{{subtotal}}", "label": "Subtotal"},
                    {"token": "{{discount}}", "label": "Descuento"},
                    {"token": "{{tax_name}}", "label": "Nombre del impuesto (ej. IVA)"},
                    {"token": "{{tax_rate_percent}}", "label": "Porcentaje impuesto"},
                    {"token": "{{tax}}", "label": "Valor del impuesto"},
                    {"token": "{{total}}", "label": "Total"},
                    {"token": "{{amount_received}}", "label": "Monto recibido"},
                    {"token": "{{change_amount}}", "label": "Cambio / Vuelto"},
                    {
                        "token": "{{invoice_notes}}",
                        "label": "Notas legales configuradas",
                    },
                    {
                        "token": "{{invoice_footer}}",
                        "label": "Pie de página configurado",
                    },
                ],
            },
            {
                "group": "Bucle de Productos",
                "variables": [
                    {"token": "{{#items}}...{{/items}}", "label": "Iteración de ítems"},
                    {"token": "{{item_name}}", "label": "Nombre del producto"},
                    {"token": "{{item_quantity}}", "label": "Cantidad"},
                    {"token": "{{item_price}}", "label": "Precio unitario"},
                    {"token": "{{item_subtotal}}", "label": "Subtotal de línea"},
                ],
            },
        ]

    @classmethod
    def get_default_starter_template(cls, document_type: str) -> dict:
        """Retorna una plantilla base segura y profesional según el tipo de documento."""
        if document_type == InvoiceTemplate.DocumentType.POS_TICKET:
            return {
                "document_type": document_type,
                "name": "Ticket POS Estándar",
                "header_content": (
                    "<div style=\"text-align:center;margin-bottom:6px;font-family:'Courier New',monospace;\">"
                    "{{company_logo}}"
                    '<div style="font-size:14px;font-weight:bold;">{{company_name}}</div>'
                    "<div>{{company_tax_id}}</div>"
                    "<div>{{company_address}} - {{company_city}}</div>"
                    "<div>Tel: {{company_phone}}</div>"
                    '<hr style="border-top:1px dashed #000;margin:6px 0;" />'
                    '<div style="font-weight:bold;">TICKET DE VENTA {{document_number}}</div>'
                    "<div>Fecha: {{document_date}}</div>"
                    "<div>Cliente: {{customer_name}}</div>"
                    "<div>Pago: {{payment_method}}</div>"
                    "</div>"
                ),
                "body_content": (
                    "<table style=\"width:100%;border-collapse:collapse;font-size:11px;font-family:'Courier New',monospace;\">"
                    '<thead><tr style="border-top:1px dashed #000;border-bottom:1px dashed #000;">'
                    '<th style="text-align:left;padding:3px 0;">Descripción</th>'
                    '<th style="text-align:center;padding:3px 0;width:40px;">Cant</th>'
                    '<th style="text-align:right;padding:3px 0;width:70px;">Total</th>'
                    "</tr></thead><tbody>"
                    "{{#items}}"
                    "<tr>"
                    '<td style="text-align:left;padding:2px 0;">{{item_name}}</td>'
                    '<td style="text-align:center;padding:2px 0;">{{item_quantity}}</td>'
                    '<td style="text-align:right;padding:2px 0;">{{item_subtotal}}</td>'
                    "</tr>"
                    "{{/items}}"
                    "</tbody></table>"
                    "<div style=\"border-top:1px dashed #000;margin-top:6px;padding-top:4px;font-size:11px;font-family:'Courier New',monospace;\">"
                    '<div style="display:flex;justify-content:space-between;"><span>Subtotal:</span><span>{{subtotal}}</span></div>'
                    '<div style="display:flex;justify-content:space-between;"><span>Descuento:</span><span>{{discount}}</span></div>'
                    '<div style="display:flex;justify-content:space-between;"><span>{{tax_name}}:</span><span>{{tax}}</span></div>'
                    '<div style="display:flex;justify-content:space-between;font-weight:bold;font-size:13px;margin-top:3px;"><span>TOTAL:</span><span>{{total}}</span></div>'
                    '<div style="display:flex;justify-content:space-between;margin-top:3px;"><span>Recibido:</span><span>{{amount_received}}</span></div>'
                    '<div style="display:flex;justify-content:space-between;"><span>Cambio:</span><span>{{change_amount}}</span></div>'
                    "</div>"
                ),
                "footer_content": (
                    "<div style=\"text-align:center;margin-top:8px;border-top:1px dashed #000;padding-top:6px;font-size:10px;font-family:'Courier New',monospace;\">"
                    "<div>{{company_receipt_footer}}</div>"
                    "</div>"
                ),
            }
        if document_type in (
            InvoiceTemplate.DocumentType.CREDIT_NOTE,
            InvoiceTemplate.DocumentType.DEBIT_NOTE,
        ):
            is_credit = document_type == InvoiceTemplate.DocumentType.CREDIT_NOTE
            note_title = "NOTA CRÉDITO" if is_credit else "NOTA DÉBITO"
            accent_color = "#dc2626" if is_credit else "#d97706"
            return {
                "document_type": document_type,
                "name": f"Plantilla Formal {note_title.title()}",
                "header_content": (
                    '<div style="display:flex;justify-content:space-between;align-items:flex-start;border-bottom:2px solid #1e293b;padding-bottom:10px;margin-bottom:12px;">'
                    '<div style="text-align:left;">'
                    "{{company_logo}}"
                    '<div style="font-size:18px;font-weight:bold;color:#0f172a;">{{company_name}}</div>'
                    '<div style="font-size:12px;color:#475569;">{{company_tax_id}}</div>'
                    '<div style="font-size:12px;color:#475569;">{{company_address}} · {{company_city}}</div>'
                    '<div style="font-size:12px;color:#475569;">Tel: {{company_phone}} · {{company_email}}</div>'
                    "</div>"
                    '<div style="text-align:right;">'
                    f'<div style="font-size:15px;font-weight:bold;color:{accent_color};">{note_title}</div>'
                    '<div style="font-size:16px;font-weight:bold;color:#0f172a;">N° {{document_number}}</div>'
                    '<div style="font-size:12px;color:#475569;">Fecha: {{document_date}}</div>'
                    '<div style="font-size:12px;color:#0f172a;"><strong>Doc. Origen:</strong> {{origin_invoice_number}}</div>'
                    "</div>"
                    "</div>"
                    '<div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:6px;padding:8px 12px;margin-bottom:12px;text-align:left;font-size:12px;">'
                    "<strong>Tercero:</strong> {{customer_name}} &nbsp;|&nbsp; "
                    "<strong>Doc:</strong> {{customer_document}} &nbsp;|&nbsp; "
                    "<strong>Tel:</strong> {{customer_phone}}<br>"
                    "<strong>Concepto:</strong> {{note_concept_label}} &nbsp;|&nbsp; "
                    "<strong>Motivo:</strong> {{adjustment_reason}}"
                    "</div>"
                ),
                "body_content": (
                    '<table style="width:100%;border-collapse:collapse;font-size:12px;margin-bottom:12px;">'
                    '<thead><tr style="background:#1e293b;color:#ffffff;">'
                    '<th style="text-align:left;padding:6px 8px;">Descripción / Concepto</th>'
                    '<th style="text-align:center;padding:6px 8px;">Cant.</th>'
                    '<th style="text-align:right;padding:6px 8px;">V. Unitario</th>'
                    '<th style="text-align:right;padding:6px 8px;">Subtotal</th>'
                    "</tr></thead><tbody>"
                    "{{#items}}"
                    '<tr style="border-bottom:1px solid #e2e8f0;">'
                    '<td style="text-align:left;padding:6px 8px;">{{item_name}}</td>'
                    '<td style="text-align:center;padding:6px 8px;">{{item_quantity}}</td>'
                    '<td style="text-align:right;padding:6px 8px;">{{item_price}}</td>'
                    '<td style="text-align:right;padding:6px 8px;">{{item_subtotal}}</td>'
                    "</tr>"
                    "{{/items}}"
                    "</tbody></table>"
                    '<div style="display:flex;justify-content:flex-end;">'
                    '<table style="width:260px;font-size:12px;border-collapse:collapse;">'
                    '<tr><td style="padding:3px 6px;color:#475569;">Subtotal:</td><td style="text-align:right;padding:3px 6px;">{{subtotal}}</td></tr>'
                    '<tr><td style="padding:3px 6px;color:#475569;">Descuento:</td><td style="text-align:right;padding:3px 6px;">{{discount}}</td></tr>'
                    '<tr><td style="padding:3px 6px;color:#475569;">{{tax_name}} ({{tax_rate_percent}}):</td><td style="text-align:right;padding:3px 6px;">{{tax}}</td></tr>'
                    '<tr style="border-top:2px solid #0f172a;font-weight:bold;font-size:14px;"><td style="padding:5px 6px;">Total Ajuste:</td><td style="text-align:right;padding:5px 6px;">{{total}}</td></tr>'
                    "</table></div>"
                ),
                "footer_content": (
                    '<div style="margin-top:14px;padding-top:8px;border-top:1px solid #cbd5e1;font-size:11px;color:#475569;text-align:left;">'
                    "<div><strong>Observaciones:</strong> {{notes}}</div>"
                    '<div style="margin-top:4px;color:#64748b;">{{dian_notice}}</div>'
                    '<div style="margin-top:6px;text-align:center;font-weight:bold;color:#0f172a;">{{invoice_footer}}</div>'
                    "</div>"
                ),
            }

        doc_title = (
            "FACTURA DE COMPRA"
            if document_type == InvoiceTemplate.DocumentType.PURCHASE_INVOICE
            else "FACTURA DE VENTA"
        )
        third_party_label = (
            "Proveedor"
            if document_type == InvoiceTemplate.DocumentType.PURCHASE_INVOICE
            else "Cliente / Tercero"
        )
        return {
            "document_type": document_type,
            "name": f"Plantilla Formal {doc_title.title()}",
            "header_content": (
                '<div style="display:flex;justify-content:space-between;align-items:flex-start;border-bottom:2px solid #1e293b;padding-bottom:10px;margin-bottom:12px;">'
                '<div style="text-align:left;">'
                "{{company_logo}}"
                '<div style="font-size:18px;font-weight:bold;color:#0f172a;">{{company_name}}</div>'
                '<div style="font-size:12px;color:#475569;">{{company_tax_id}}</div>'
                '<div style="font-size:12px;color:#475569;">{{company_address}} · {{company_city}}</div>'
                '<div style="font-size:12px;color:#475569;">Tel: {{company_phone}} · {{company_email}}</div>'
                "</div>"
                '<div style="text-align:right;">'
                f'<div style="font-size:14px;font-weight:bold;color:#2563eb;">{doc_title}</div>'
                '<div style="font-size:16px;font-weight:bold;color:#0f172a;">N° {{document_number}}</div>'
                '<div style="font-size:12px;color:#475569;">Fecha: {{document_date}}</div>'
                '<div style="font-size:12px;color:#475569;">Pago: {{payment_method}}</div>'
                "</div>"
                "</div>"
                '<div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:6px;padding:8px 12px;margin-bottom:12px;text-align:left;font-size:12px;">'
                f"<strong>{third_party_label}:</strong> {{{{customer_name}}}} &nbsp;|&nbsp; "
                "<strong>Doc:</strong> {{customer_document}} &nbsp;|&nbsp; "
                "<strong>Tel:</strong> {{customer_phone}}<br>"
                "<strong>Dirección:</strong> {{customer_address}}"
                "</div>"
            ),
            "body_content": (
                '<table style="width:100%;border-collapse:collapse;font-size:12px;margin-bottom:12px;">'
                '<thead><tr style="background:#1e293b;color:#ffffff;">'
                '<th style="text-align:left;padding:6px 8px;">Descripción</th>'
                '<th style="text-align:center;padding:6px 8px;">Cant.</th>'
                '<th style="text-align:right;padding:6px 8px;">V. Unitario</th>'
                '<th style="text-align:right;padding:6px 8px;">Subtotal</th>'
                "</tr></thead><tbody>"
                "{{#items}}"
                '<tr style="border-bottom:1px solid #e2e8f0;">'
                '<td style="text-align:left;padding:6px 8px;">{{item_name}}</td>'
                '<td style="text-align:center;padding:6px 8px;">{{item_quantity}}</td>'
                '<td style="text-align:right;padding:6px 8px;">{{item_price}}</td>'
                '<td style="text-align:right;padding:6px 8px;">{{item_subtotal}}</td>'
                "</tr>"
                "{{/items}}"
                "</tbody></table>"
                '<div style="display:flex;justify-content:flex-end;">'
                '<table style="width:260px;font-size:12px;border-collapse:collapse;">'
                '<tr><td style="padding:3px 6px;color:#475569;">Subtotal:</td><td style="text-align:right;padding:3px 6px;">{{subtotal}}</td></tr>'
                '<tr><td style="padding:3px 6px;color:#475569;">Descuento:</td><td style="text-align:right;padding:3px 6px;">{{discount}}</td></tr>'
                '<tr><td style="padding:3px 6px;color:#475569;">{{tax_name}} ({{tax_rate_percent}}):</td><td style="text-align:right;padding:3px 6px;">{{tax}}</td></tr>'
                '<tr style="border-top:2px solid #0f172a;font-weight:bold;font-size:14px;"><td style="padding:5px 6px;">Total:</td><td style="text-align:right;padding:5px 6px;">{{total}}</td></tr>'
                "</table></div>"
            ),
            "footer_content": (
                '<div style="margin-top:14px;padding-top:8px;border-top:1px solid #cbd5e1;font-size:11px;color:#475569;text-align:left;">'
                "<div><strong>Observaciones:</strong> {{notes}}</div>"
                '<div style="margin-top:4px;">{{invoice_notes}}</div>'
                '<div style="margin-top:6px;text-align:center;font-weight:bold;color:#0f172a;">{{invoice_footer}}</div>'
                "</div>"
            ),
        }

    @classmethod
    def render_preview_sections(
        cls,
        *,
        document_type: str,
        name: str,
        header_content: Optional[str],
        body_content: Optional[str],
        footer_content: Optional[str],
        company_id: Optional[int] = None,
        sample_data: Optional[dict] = None,
        request=None,
        template_id: Optional[int] = None,
    ) -> dict:
        """
        Motor seguro de previsualización compartida entre plantillas guardadas y borradores.
        Escapa todos los valores dinámicos y restringe las variables permitidas.
        """
        cls.validate_content_security(header_content)
        cls.validate_content_security(body_content)
        cls.validate_content_security(footer_content)
        cls.validate_placeholders(header_content, body_content, footer_content)

        from apps.company_info.selectors.company_info_selector import (
            CompanyInfoSelector,
        )
        from apps.configuration.services.company_parameter_service import (
            CompanyParameterService,
        )
        from apps.configuration.services.monetary_service import MonetaryService

        company = CompanyInfoSelector.get_current(company_id=company_id)
        cfg = CompanyParameterService.get_company_settings_bundle(
            company_id,
            (
                "SYSTEM_NAME",
                "TAX_NAME",
                "DEFAULT_TAX_RATE",
                "TAX_ENABLED",
                "INVOICE_PREFIX",
                "INVOICE_NOTES",
                "INVOICE_FOOTER",
            ),
        )

        comp_name = (
            company.business_name
            if company
            else str(cfg.get("SYSTEM_NAME") or "Software P.M.E.")
        )
        comp_trade_name = (
            company.trade_name if company and company.trade_name else comp_name
        )
        comp_tax_id = f"NIT: {company.tax_id}" if company and company.tax_id else ""
        comp_phone = (company.phone or company.mobile) if company else ""
        comp_address = company.address if company else ""
        comp_email = company.email if company else ""
        comp_city = company.city if company else ""
        comp_website = company.website if company else ""
        comp_footer = (
            company.receipt_footer if company and company.receipt_footer else ""
        ) or str(cfg.get("INVOICE_FOOTER") or "")

        logo_html = ""
        if company and getattr(company, "logo", None):
            try:
                raw_url = (
                    request.build_absolute_uri(company.logo.url)
                    if request is not None
                    else company.logo.url
                )
                logo_html = (
                    f'<img src="{html.escape(raw_url, quote=True)}" '
                    f'alt="{html.escape(comp_trade_name, quote=True)}" '
                    f'style="max-height:52px;max-width:160px;object-fit:contain;margin-bottom:4px;" />'
                )
            except Exception:
                logo_html = ""

        tax_rate_raw = cfg.get("DEFAULT_TAX_RATE", "0.19")
        try:
            rate_num = float(tax_rate_raw)
            tax_pct_str = (
                f"{rate_num * 100:.0f}%" if rate_num <= 1 else f"{rate_num:.0f}%"
            )
        except (TypeError, ValueError):
            tax_pct_str = "19%"

        inv_prefix = str(cfg.get("INVOICE_PREFIX") or "FAC").strip().upper()
        doc_data = sample_data or {}

        def _fmt_sample_money(raw_val, default_numeric: float) -> str:
            if raw_val is None:
                return MonetaryService.format_money(
                    default_numeric, company_id=company_id
                )
            if isinstance(raw_val, (int, float)):
                return MonetaryService.format_money(raw_val, company_id=company_id)
            return str(raw_val)

        doc_number = doc_data.get("document_number", f"{inv_prefix}-000001")
        doc_date = doc_data.get("document_date", "2026-10-26 14:30")
        doc_type_labels = dict(InvoiceTemplate.DocumentType.choices)
        customer_name = doc_data.get("customer_name", "Cliente de Prueba S.A.S.")
        subtotal = _fmt_sample_money(doc_data.get("subtotal"), 47000)
        discount = _fmt_sample_money(doc_data.get("discount"), 0)
        tax = _fmt_sample_money(
            doc_data.get("tax"), 8930 if cfg.get("TAX_ENABLED", True) else 0
        )
        total = _fmt_sample_money(
            doc_data.get("total"), 55930 if cfg.get("TAX_ENABLED", True) else 47000
        )
        amount_received = _fmt_sample_money(doc_data.get("amount_received"), 60000)
        change_amount = _fmt_sample_money(doc_data.get("change_amount"), 4070)

        replacements = {
            "company_name": html.escape(str(comp_name)),
            "company_trade_name": html.escape(str(comp_trade_name)),
            "company_tax_id": html.escape(str(comp_tax_id)),
            "company_phone": html.escape(str(comp_phone)),
            "company_address": html.escape(str(comp_address)),
            "company_email": html.escape(str(comp_email)),
            "company_city": html.escape(str(comp_city)),
            "company_website": html.escape(str(comp_website)),
            "company_receipt_footer": html.escape(str(comp_footer)),
            "company_logo": logo_html,
            "system_name": html.escape(
                str(cfg.get("SYSTEM_NAME") or "Software P.M.E.")
            ),
            "tax_name": html.escape(str(cfg.get("TAX_NAME") or "IVA")),
            "tax_rate_percent": html.escape(tax_pct_str),
            "invoice_notes": html.escape(str(cfg.get("INVOICE_NOTES") or "")),
            "invoice_footer": html.escape(str(cfg.get("INVOICE_FOOTER") or "")),
            "document_number": html.escape(str(doc_number)),
            "document_date": html.escape(str(doc_date)),
            "document_type_label": html.escape(
                str(doc_type_labels.get(document_type, document_type))
            ),
            "customer_name": html.escape(str(customer_name)),
            "customer_document": html.escape(
                str(doc_data.get("customer_document", "900.123.456-7"))
            ),
            "customer_address": html.escape(
                str(doc_data.get("customer_address", "Cra 15 # 80-40"))
            ),
            "customer_phone": html.escape(
                str(doc_data.get("customer_phone", "300 555 0199"))
            ),
            "sale_number": html.escape(str(doc_data.get("sale_number", "VTA-000001"))),
            "origin_invoice_number": html.escape(
                str(doc_data.get("origin_invoice_number", "FAC-000001"))
            ),
            "adjustment_reason": html.escape(
                str(doc_data.get("adjustment_reason", "Ajuste comercial autorizado"))
            ),
            "note_concept_label": html.escape(
                str(doc_data.get("note_concept_label", "Ajuste documental"))
            ),
            "dian_notice": html.escape(
                str(
                    doc_data.get(
                        "dian_notice",
                        "Documento de ajuste interno comercial. No equivale a nota electrónica validada por la DIAN sin transmisión XML/CUDE.",
                    )
                )
            ),
            "payment_method": html.escape(
                str(doc_data.get("payment_method", "Efectivo"))
            ),
            "notes": html.escape(str(doc_data.get("notes", "Entrega inmediata."))),
            "subtotal": html.escape(str(subtotal)),
            "discount": html.escape(str(discount)),
            "tax": html.escape(str(tax)),
            "total": html.escape(str(total)),
            "amount_received": html.escape(str(amount_received)),
            "change_amount": html.escape(str(change_amount)),
        }

        sample_items = doc_data.get("items") or [
            {
                "product_name": "Tornillo Drywall 1/2 pulg (Caja x 100)",
                "quantity": 2,
                "unit_price": MonetaryService.format_money(
                    15000, company_id=company_id
                ),
                "subtotal": MonetaryService.format_money(30000, company_id=company_id),
            },
            {
                "product_name": "Martillo de Uña 16oz Mango Fibra",
                "quantity": 1,
                "unit_price": MonetaryService.format_money(
                    17000, company_id=company_id
                ),
                "subtotal": MonetaryService.format_money(17000, company_id=company_id),
            },
        ]

        def _render_section(content: Optional[str]) -> str:
            if not content:
                return ""
            parsed = content
            for key, val in replacements.items():
                pattern = r"\{\{\s*" + re.escape(key) + r"\s*\}\}"
                parsed = re.sub(pattern, lambda _m, v=val: v, parsed)

            loop_pattern = re.compile(r"\{\{#items\}\}([\s\S]*?)\{\{/items\}\}")

            def _replace_loop(match):
                item_tmpl = match.group(1)
                rows = []
                for item in sample_items:
                    row = item_tmpl
                    p_name = html.escape(
                        str(
                            item.get("product_name")
                            or item.get("item_name")
                            or item.get("description")
                            or "Concepto / Producto"
                        )
                    )
                    qty = html.escape(
                        str(item.get("quantity") or item.get("item_quantity", 1))
                    )
                    raw_price = item.get("unit_price") or item.get("item_price")
                    price = html.escape(
                        MonetaryService.format_money(raw_price, company_id=company_id)
                        if isinstance(raw_price, (int, float))
                        else str(raw_price or "$0.00")
                    )
                    raw_subt = item.get("subtotal") or item.get("item_subtotal")
                    subt = html.escape(
                        MonetaryService.format_money(raw_subt, company_id=company_id)
                        if isinstance(raw_subt, (int, float))
                        else str(raw_subt or "$0.00")
                    )
                    row = re.sub(
                        r"\{\{\s*(item_name|product_name)\s*\}\}",
                        lambda _m, v=p_name: v,
                        row,
                    )
                    row = re.sub(
                        r"\{\{\s*(item_quantity|quantity)\s*\}\}",
                        lambda _m, v=qty: v,
                        row,
                    )
                    row = re.sub(
                        r"\{\{\s*(item_price|unit_price|price)\s*\}\}",
                        lambda _m, v=price: v,
                        row,
                    )
                    row = re.sub(
                        r"\{\{\s*(item_subtotal|subtotal)\s*\}\}",
                        lambda _m, v=subt: v,
                        row,
                    )
                    rows.append(row)
                return "".join(rows)

            parsed = loop_pattern.sub(_replace_loop, parsed)
            return parsed

        rendered_header = _render_section(header_content)
        rendered_body = _render_section(body_content)
        rendered_footer = _render_section(footer_content)

        is_pos = document_type == InvoiceTemplate.DocumentType.POS_TICKET
        container_style = (
            "font-family: 'Courier New', Courier, monospace; font-size: 12px; margin: 0 auto; width: 100%; max-width: 310px; background: #fff; padding: 12px; color: #000;"
            if is_pos
            else "font-family: 'Segoe UI', Roboto, Arial, sans-serif; font-size: 13px; margin: 0 auto; width: 100%; max-width: 780px; background: #fff; padding: 20px; color: #0f172a;"
        )

        full_html = (
            f'<div class="document-render-container" style="{container_style}">'
            f'<div class="document-header">{rendered_header}</div>'
            f'<div class="document-body">{rendered_body}</div>'
            f'<div class="document-footer">{rendered_footer}</div>'
            f"</div>"
        )

        return {
            "template_id": template_id,
            "name": name,
            "document_type": document_type,
            "rendered_header": rendered_header,
            "rendered_body": rendered_body,
            "rendered_footer": rendered_footer,
            "full_html": full_html,
        }

    @classmethod
    def preview_template(
        cls,
        template: InvoiceTemplate,
        sample_data: Optional[dict] = None,
        request=None,
        company_id: Optional[int] = None,
    ) -> dict:
        """
        Genera una vista previa renderizada de la plantilla con datos de ejemplo y
        la información corporativa activa actual, sin persistir ninguna factura.
        """
        comp_id = company_id or getattr(template, "company_id", None)
        return cls.render_preview_sections(
            document_type=template.document_type,
            name=template.name,
            header_content=template.header_content,
            body_content=template.body_content,
            footer_content=template.footer_content,
            company_id=comp_id,
            sample_data=sample_data,
            request=request,
            template_id=template.pk,
        )

    @staticmethod
    def _invalidate_cache(doc_type: str, company_id: int | None = None) -> None:
        if company_id:
            cache.delete(f"invoice_default_template_{company_id}_{doc_type}")
        else:
            cache.delete(f"invoice_default_template_{doc_type}")

    @staticmethod
    def _scope_default_qs(document_type: str, company_id: int | None):
        qs = InvoiceTemplate.objects.filter(
            document_type=document_type,
            is_default=True,
        )
        if company_id is not None:
            return qs.filter(company_id=company_id)
        return qs.filter(company__isnull=True)

    @staticmethod
    @transaction.atomic
    def set_default(template: InvoiceTemplate) -> InvoiceTemplate:
        """
        Establece la plantilla indicada como la predeterminada para su tipo de documento
        dentro de su misma empresa, desactivando cualquier otra plantilla por defecto.
        """
        template = InvoiceTemplate.objects.select_for_update().get(pk=template.pk)
        InvoiceTemplateService._scope_default_qs(
            template.document_type, getattr(template, "company_id", None)
        ).exclude(pk=template.pk).update(is_default=False)

        template.is_default = True
        template.save(update_fields=["is_default", "updated_at"])

        InvoiceTemplateService._invalidate_cache(
            template.document_type, getattr(template, "company_id", None)
        )
        return template

    @staticmethod
    @transaction.atomic
    def create_template(
        dto: InvoiceTemplateCreateDTO,
        company_id: int | None = None,
    ) -> InvoiceTemplate:
        effective_company_id = (
            company_id if company_id is not None else getattr(dto, "company_id", None)
        )
        # Validar seguridad y variables
        InvoiceTemplateService.validate_content_security(dto.header_content)
        InvoiceTemplateService.validate_content_security(dto.body_content)
        InvoiceTemplateService.validate_content_security(dto.footer_content)
        InvoiceTemplateService.validate_placeholders(
            dto.header_content, dto.body_content, dto.footer_content
        )
        # Si se marca como default, desactivar otros default solo dentro de la misma empresa
        if dto.is_default:
            InvoiceTemplateService._scope_default_qs(
                dto.document_type, effective_company_id
            ).update(is_default=False)

        template = InvoiceTemplate.objects.create(
            company_id=effective_company_id,
            name=dto.name,
            document_type=dto.document_type,
            header_content=dto.header_content,
            body_content=dto.body_content,
            footer_content=dto.footer_content,
            is_default=dto.is_default,
        )

        InvoiceTemplateService._invalidate_cache(
            dto.document_type, getattr(template, "company_id", None)
        )
        return template

    @staticmethod
    @transaction.atomic
    def update_template(
        template: InvoiceTemplate, dto: InvoiceTemplateUpdateDTO
    ) -> InvoiceTemplate:
        template = InvoiceTemplate.objects.select_for_update().get(pk=template.pk)
        header_to_check = (
            dto.header_content
            if dto.header_content is not None
            else template.header_content
        )
        body_to_check = (
            dto.body_content if dto.body_content is not None else template.body_content
        )
        footer_to_check = (
            dto.footer_content
            if dto.footer_content is not None
            else template.footer_content
        )

        if dto.header_content is not None:
            InvoiceTemplateService.validate_content_security(dto.header_content)
        if dto.body_content is not None:
            InvoiceTemplateService.validate_content_security(dto.body_content)
        if dto.footer_content is not None:
            InvoiceTemplateService.validate_content_security(dto.footer_content)

        InvoiceTemplateService.validate_placeholders(
            header_to_check, body_to_check, footer_to_check
        )

        if dto.name is not None:
            template.name = dto.name
        if dto.header_content is not None:
            template.header_content = dto.header_content
        if dto.body_content is not None:
            template.body_content = dto.body_content
        if dto.footer_content is not None:
            template.footer_content = dto.footer_content

        if dto.is_default is not None:
            if dto.is_default and not template.is_default:
                InvoiceTemplateService._scope_default_qs(
                    template.document_type, getattr(template, "company_id", None)
                ).exclude(pk=template.pk).update(is_default=False)
            template.is_default = dto.is_default

        template.save(
            update_fields=[
                "name",
                "header_content",
                "body_content",
                "footer_content",
                "is_default",
                "updated_at",
            ]
        )

        InvoiceTemplateService._invalidate_cache(
            template.document_type, getattr(template, "company_id", None)
        )
        return template

    @staticmethod
    @transaction.atomic
    def deactivate_template(template: InvoiceTemplate) -> None:
        template = InvoiceTemplate.objects.select_for_update().get(pk=template.pk)
        if not template.is_active:
            raise ValidationError("La plantilla ya se encuentra inactiva.")

        InvoiceTemplateService().delete(template)
        InvoiceTemplateService._invalidate_cache(
            template.document_type, getattr(template, "company_id", None)
        )

    @staticmethod
    @transaction.atomic
    def restore_template(template: InvoiceTemplate) -> InvoiceTemplate:
        """
        Restaura una plantilla de factura previamente desactivada.
        """
        template = InvoiceTemplate.all_objects.select_for_update().get(pk=template.pk)
        if template.is_active:
            return template

        restored = InvoiceTemplateService().restore(template)
        InvoiceTemplateService._invalidate_cache(
            template.document_type, getattr(template, "company_id", None)
        )
        return restored

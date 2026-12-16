from __future__ import annotations

from datetime import date

from rest_framework import status

from apps.core.helpers.boolean_parser import parse_bool
from apps.core.security import HasPermission
from apps.core.views.base_viewset import BaseAPIView
from apps.finance.docs.reports_docs import (
    cash_flow_report_schema,
    profitability_report_schema,
    vat_report_schema,
)
from apps.finance.selectors.financial_reports_selector import (
    CashFlowReportSelector,
    ProfitabilityReportSelector,
    VatReportSelector,
)
from apps.users.permissions import IsAuthenticatedAndActive


class BaseFinancialReportView(BaseAPIView):
    """Base común multiempresa y con permisos para reportes financieros."""

    permission_classes = [
        IsAuthenticatedAndActive,
        HasPermission("reports.view") | HasPermission("finance.view"),
    ]

    @staticmethod
    def _parse_date(raw: str | None) -> tuple[date | None, bool]:
        if not raw or not str(raw).strip():
            return None, True
        try:
            return date.fromisoformat(str(raw).strip()), True
        except ValueError:
            return None, False

    @staticmethod
    def _parse_int(raw: str | None) -> tuple[int | None, bool]:
        if not raw or not str(raw).strip():
            return None, True
        try:
            return int(str(raw).strip()), True
        except ValueError:
            return None, False


class ProfitabilityReportView(BaseFinancialReportView):
    """GET /api/v1/reports/profitability/"""

    @profitability_report_schema
    def get(self, request):
        company_id = self.get_company_id(request)
        if company_id is None:
            return self.error_response(
                message="Se requiere una empresa activa para consultar rentabilidad.",
                code="COMPANY_REQUIRED",
                status_code=status.HTTP_403_FORBIDDEN,
            )

        date_from, ok_from = self._parse_date(
            request.query_params.get("date_from") or request.query_params.get("start_date")
        )
        date_to, ok_to = self._parse_date(
            request.query_params.get("date_to") or request.query_params.get("end_date")
        )
        product_id, ok_prod = self._parse_int(request.query_params.get("product_id"))
        category_id, ok_cat = self._parse_int(request.query_params.get("category_id"))

        if not (ok_from and ok_to and ok_prod and ok_cat):
            return self.error_response(
                message="Parámetros de fecha o identificador inválidos.",
                code="INVALID_REPORT_FILTERS",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        group_by = request.query_params.get("group_by") or "product"
        report = ProfitabilityReportSelector.get_profitability_report(
            company_id=company_id,
            date_from=date_from,
            date_to=date_to,
            product_id=product_id,
            category_id=category_id,
            group_by=group_by,
        )
        return self.success_response(
            message="Reporte de rentabilidad obtenido correctamente.",
            code="PROFITABILITY_REPORT_FETCHED",
            data=report,
            status_code=status.HTTP_200_OK,
        )


class VatReportView(BaseFinancialReportView):
    """GET /api/v1/reports/vat/"""

    @vat_report_schema
    def get(self, request):
        company_id = self.get_company_id(request)
        if company_id is None:
            return self.error_response(
                message="Se requiere una empresa activa para consultar el reporte de IVA.",
                code="COMPANY_REQUIRED",
                status_code=status.HTTP_403_FORBIDDEN,
            )

        date_from, ok_from = self._parse_date(
            request.query_params.get("date_from") or request.query_params.get("start_date")
        )
        date_to, ok_to = self._parse_date(
            request.query_params.get("date_to") or request.query_params.get("end_date")
        )
        if not (ok_from and ok_to):
            return self.error_response(
                message="El rango de fechas debe tener formato YYYY-MM-DD.",
                code="INVALID_DATE",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        report = VatReportSelector.get_vat_report(
            company_id=company_id,
            date_from=date_from,
            date_to=date_to,
        )
        return self.success_response(
            message="Reporte de IVA obtenido correctamente.",
            code="VAT_REPORT_FETCHED",
            data=report,
            status_code=status.HTTP_200_OK,
        )


class CashFlowReportView(BaseFinancialReportView):
    """GET /api/v1/reports/cash-flow/"""

    @cash_flow_report_schema
    def get(self, request):
        company_id = self.get_company_id(request)
        if company_id is None:
            return self.error_response(
                message="Se requiere una empresa activa para consultar flujo de caja.",
                code="COMPANY_REQUIRED",
                status_code=status.HTTP_403_FORBIDDEN,
            )

        date_from, ok_from = self._parse_date(
            request.query_params.get("date_from") or request.query_params.get("start_date")
        )
        date_to, ok_to = self._parse_date(
            request.query_params.get("date_to") or request.query_params.get("end_date")
        )
        account_id, ok_acc = self._parse_int(request.query_params.get("account_id"))
        if not (ok_from and ok_to and ok_acc):
            return self.error_response(
                message="Parámetros de fecha o cuenta inválidos.",
                code="INVALID_REPORT_FILTERS",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        group_by = request.query_params.get("group_by") or "day"
        payment_method = request.query_params.get("payment_method") or None
        include_transfers = bool(
            parse_bool(request.query_params.get("include_transfers"))
        )

        report = CashFlowReportSelector.get_cash_flow_report(
            company_id=company_id,
            date_from=date_from,
            date_to=date_to,
            group_by=group_by,
            account_id=account_id,
            payment_method=payment_method,
            include_transfers=include_transfers,
        )
        return self.success_response(
            message="Reporte de flujo de caja obtenido correctamente.",
            code="CASH_FLOW_REPORT_FETCHED",
            data=report,
            status_code=status.HTTP_200_OK,
        )

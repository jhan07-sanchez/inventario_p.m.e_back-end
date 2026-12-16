from datetime import timedelta
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.cash.dto.cash_session_dto import CashSessionOpenDto
from apps.cash.models.cash_register import CashRegister
from apps.cash.services.cash_session_service import CashSessionService
from apps.categories.models.category import Category
from apps.company_info.models import CompanyInfo
from apps.core.enums import PaymentMethod
from apps.customers.models import Customer
from apps.finance.models.financial_account import FinancialAccount
from apps.finance.models.financial_movement import FinancialMovement
from apps.inventory.models import Inventory, InventoryMovement
from apps.invoices.models import Invoice, InvoiceTemplate
from apps.products.models import Product
from apps.purchases.dto.purchase_dto import PurchaseCreateDTO, PurchaseDetailCreateDTO
from apps.purchases.selectors.purchase_payable_selector import PurchasePayableSelector
from apps.purchases.services.purchase_service import PurchaseService
from apps.sales.dto.sale_detail_dto import SaleDetailDto
from apps.sales.dto.sale_dto import SaleCreateDto
from apps.sales.selectors.sale_selector import SaleSelector
from apps.sales.services.sale_service import SaleService
from apps.subscriptions.models import Plan
from apps.subscriptions.services.subscription_service import SubscriptionService
from apps.suppliers.models import Supplier
from apps.users.models import CompanyMembership, Role, User, UserRole


class CreditDebitNotesAndPartialReturnsTests(TestCase):
    """
    Suite integral v1.18.0:
    - Notas Crédito (CREDIT_NOTE) y Notas Débito (DEBIT_NOTE) sobre ventas y compras.
    - Devoluciones parciales (POST /sales/{id}/partial-return/ y /purchases/{id}/partial-return/).
    - Coherencia financiera con CxC, CxP, Tesorería, Caja e Inventario (Kardex).
    - Idempotencia, control de cantidades devolvibles y aislamiento multiempresa.
    - Plantillas documentales NC/ND en Centro de Configuración.
    """

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.today = timezone.localdate()

        self.company_a = CompanyInfo.objects.create(
            business_name="Empresa A Notas S.A.S.", tax_id="900900001-1"
        )
        self.company_b = CompanyInfo.objects.create(
            business_name="Empresa B Notas S.A.S.", tax_id="900900002-2"
        )

        self.plan = Plan.objects.create(
            code="NOTES_PLAN",
            name="Plan Notas",
            price=Decimal("0.00"),
            billing_cycle=Plan.BillingCycle.MONTHLY,
            max_users=10,
            max_products=1000,
            max_invoices_per_month=1000,
            enabled_modules=[
                "sales",
                "purchases",
                "inventory",
                "invoices",
                "finance",
                "cash",
                "products",
                "categories",
                "customers",
                "suppliers",
                "settings",
            ],
            is_active=True,
        )
        SubscriptionService.assign_or_renew_plan(
            self.company_a, self.plan, duration_days=365
        )
        SubscriptionService.assign_or_renew_plan(
            self.company_b, self.plan, duration_days=365
        )

        self.role_full = Role.objects.create(
            role_name="notes_full",
            permissions={
                "sales.view": True,
                "sales.create": True,
                "sales.update": True,
                "purchases.view": True,
                "purchases.create": True,
                "purchases.update": True,
                "invoices.view": True,
                "invoices.create": True,
                "invoices.update": True,
                "inventory.view": True,
                "finance.view": True,
                "finance.update": True,
                "settings.view": True,
                "settings.update": True,
            },
        )

        self.user_a = User.objects.create_user(
            username="notes_a",
            password="Password123!",
            email="notes_a@example.com",
            document_number="84000001",
        )
        UserRole.objects.create(user=self.user_a, role=self.role_full)
        CompanyMembership.objects.create(
            user=self.user_a,
            company=self.company_a,
            role=self.role_full,
            is_owner=True,
            is_active=True,
            status=CompanyMembership.MembershipStatus.ACTIVE,
        )

        self.user_b = User.objects.create_user(
            username="notes_b",
            password="Password123!",
            email="notes_b@example.com",
            document_number="84000002",
        )
        UserRole.objects.create(user=self.user_b, role=self.role_full)
        CompanyMembership.objects.create(
            user=self.user_b,
            company=self.company_b,
            role=self.role_full,
            is_owner=True,
            is_active=True,
            status=CompanyMembership.MembershipStatus.ACTIVE,
        )

        cat_a = Category.objects.create(company=self.company_a, name="Cat NA")
        self.prod_a1 = Product.objects.create(
            company=self.company_a,
            code="NA-01",
            name="Taladro Percutor",
            category=cat_a,
            purchase_price=Decimal("100.00"),
            sale_price=Decimal("200.00"),
        )
        self.inv_a1 = Inventory.objects.create(
            product=self.prod_a1,
            current_stock=Decimal("20.00"),
            minimum_stock=Decimal("2.00"),
        )
        self.prod_a2 = Product.objects.create(
            company=self.company_a,
            code="NA-02",
            name="Broca SDS",
            category=cat_a,
            purchase_price=Decimal("25.00"),
            sale_price=Decimal("50.00"),
        )
        self.inv_a2 = Inventory.objects.create(
            product=self.prod_a2,
            current_stock=Decimal("30.00"),
            minimum_stock=Decimal("2.00"),
        )

        self.cust_a = Customer.objects.create(
            company=self.company_a,
            document_type="NIT",
            document_number="900111222-1",
            business_name="Constructora Alfa",
        )
        self.sup_a = Supplier.objects.create(
            company=self.company_a,
            document_type="NIT",
            document_number="800111222-9",
            business_name="Importadora Beta",
        )

        # Plantillas base de venta y compra
        InvoiceTemplate.objects.create(
            company=self.company_a,
            name="Venta Std",
            document_type=InvoiceTemplate.DocumentType.SALE_INVOICE,
            is_default=True,
            is_active=True,
        )
        InvoiceTemplate.objects.create(
            company=self.company_a,
            name="Compra Std",
            document_type=InvoiceTemplate.DocumentType.PURCHASE_INVOICE,
            is_default=True,
            is_active=True,
        )

        # Cuentas financieras y caja para reembolsos
        self.bank_a = FinancialAccount.objects.create(
            company=self.company_a,
            name="Banco Principal",
            account_type=FinancialAccount.AccountType.BANK,
            currency="COP",
            initial_balance=Decimal("5000.00"),
            current_balance=Decimal("5000.00"),
        )
        self.cash_acc_a = FinancialAccount.objects.create(
            company=self.company_a,
            name="Caja General",
            account_type=FinancialAccount.AccountType.CASH,
            currency="COP",
            initial_balance=Decimal("1000.00"),
            current_balance=Decimal("1000.00"),
        )
        reg = CashRegister.objects.create(
            company=self.company_a, name="Caja 1", is_active=True
        )
        self.session_a = CashSessionService.open_session(
            CashSessionOpenDto(
                cash_register_id=reg.pk,
                opening_balance=Decimal("500.00"),
            ),
            self.user_a,
            company_id=self.company_a.pk,
        )

    def _create_completed_sale(self, *, payment_method: str, tax: Decimal = Decimal("0.00")):
        sale = SaleService.create_sale(
            SaleCreateDto(
                customer_id=self.cust_a.pk,
                company_id=self.company_a.pk,
                payment_method=payment_method,
                tax=tax,
                due_date=self.today + timedelta(days=15) if payment_method == PaymentMethod.CREDIT else None,
                details=(
                    SaleDetailDto(
                        product_id=self.prod_a1.pk,
                        quantity=Decimal("2.00"),
                        unit_price=Decimal("200.00"),
                    ),
                    SaleDetailDto(
                        product_id=self.prod_a2.pk,
                        quantity=Decimal("4.00"),
                        unit_price=Decimal("50.00"),
                    ),
                ),
            ),
            self.user_a,
        )
        sale._pending_due_date = self.today + timedelta(days=15) if payment_method == PaymentMethod.CREDIT else None
        sale._financial_account_id = self.bank_a.pk if payment_method == PaymentMethod.TRANSFER else self.cash_acc_a.pk
        sale = SaleService.complete_sale(sale, self.user_a)
        invoice = Invoice.objects.get(
            sale=sale, document_type=Invoice.DocumentType.SALE_INVOICE
        )
        return sale, invoice

    def test_partial_return_on_paid_sale_with_refund_and_idempotency(self):
        # Venta por transferencia: 2 x 200 + 4 x 50 = 600 + 114 IVA = 714.00
        sale, orig_inv = self._create_completed_sale(
            payment_method=PaymentMethod.TRANSFER, tax=Decimal("114.00")
        )
        self.assertEqual(sale.total, Decimal("714.00"))
        self.inv_a1.refresh_from_db()
        self.assertEqual(self.inv_a1.current_stock, Decimal("18.00"))
        self.bank_a.refresh_from_db()
        self.assertEqual(self.bank_a.current_balance, Decimal("5714.00"))

        self.client.force_authenticate(user=self.user_a)
        url = f"/api/v1/sales/{sale.id_sale}/partial-return/"
        payload = {
            "items": [{"product_id": self.prod_a1.pk, "quantity": "1.00"}],
            "reason": "Equipo con falla eléctrica de fábrica",
            "refund": True,
            "refund_method": PaymentMethod.TRANSFER,
            "financial_account_id": self.bank_a.pk,
        }
        headers = {
            "HTTP_X_COMPANY_ID": str(self.company_a.pk),
            "HTTP_IDEMPOTENCY_KEY": "ret-sale-key-001",
        }
        res = self.client.post(url, payload, format="json", **headers)
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.data)
        nc_data = res.data["data"]["credit_note"]
        self.assertEqual(nc_data["document_type"], Invoice.DocumentType.CREDIT_NOTE)
        self.assertEqual(nc_data["origin_invoice"], orig_inv.pk)
        # Proporcional: 200 + (114 * 200 / 600) = 238.00
        self.assertEqual(Decimal(nc_data["total"]), Decimal("238.00"))
        self.assertEqual(Decimal(nc_data["refunded_amount"]), Decimal("238.00"))

        # Inventario reingresó 1 unidad (18 -> 19) y Kardex registró ENTRY
        self.inv_a1.refresh_from_db()
        self.assertEqual(self.inv_a1.current_stock, Decimal("19.00"))
        self.assertTrue(
            InventoryMovement.objects.filter(
                inventory=self.inv_a1,
                movement_type=InventoryMovement.MovementType.ENTRY,
                reference__startswith="NC ",
                quantity=Decimal("1.00"),
            ).exists()
        )

        # Tesorería descontó el reembolso exacto (5714 - 238 = 5476)
        self.bank_a.refresh_from_db()
        self.assertEqual(self.bank_a.current_balance, Decimal("5476.00"))
        self.assertTrue(
            FinancialMovement.objects.filter(
                origin_type=FinancialMovement.OriginType.CREDIT_NOTE,
                origin_id=nc_data["id"],
                movement_type=FinancialMovement.MovementType.OUTFLOW,
                amount=Decimal("238.00"),
            ).exists()
        )

        # Misma clave de idempotencia retorna mismo resultado sin duplicar NC ni stock
        res_dup = self.client.post(url, payload, format="json", **headers)
        self.assertEqual(res_dup.status_code, status.HTTP_200_OK)
        self.inv_a1.refresh_from_db()
        self.assertEqual(self.inv_a1.current_stock, Decimal("19.00"))
        self.assertEqual(
            Invoice.objects.filter(
                origin_invoice=orig_inv, document_type=Invoice.DocumentType.CREDIT_NOTE
            ).count(),
            1,
        )

        # Intentar devolver más unidades de las restantes (queda 1 de Taladro, pide 2) -> 400
        res_over = self.client.post(
            url,
            {
                "items": [{"product_id": self.prod_a1.pk, "quantity": "2.00"}],
                "reason": "Intento de devolución excedente",
            },
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res_over.status_code, status.HTTP_400_BAD_REQUEST)

        # La venta y factura originales conservan intacto su total histórico
        sale.refresh_from_db()
        orig_inv.refresh_from_db()
        self.assertEqual(sale.total, Decimal("714.00"))
        self.assertEqual(orig_inv.total, Decimal("714.00"))

    def test_credit_note_and_debit_note_adjust_receivables_and_payables(self):
        # 1. Venta a crédito por 600.00
        sale, orig_sale_inv = self._create_completed_sale(payment_method=PaymentMethod.CREDIT)
        self.client.force_authenticate(user=self.user_a)

        # Emitir Nota Crédito por descuento comercial de $100.00 (sin movimiento inventario)
        nc_res = self.client.post(
            f"/api/v1/invoices/{orig_sale_inv.pk}/credit-note/",
            {
                "reason": "Descuento comercial por volumen acordado",
                "note_concept": Invoice.NoteConcept.VALUE_DISCOUNT,
                "affects_inventory": False,
                "items": [
                    {
                        "description": "Ajuste descuento comercial factura",
                        "quantity": "1.00",
                        "unit_price": "100.00",
                    }
                ],
            },
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(nc_res.status_code, status.HTTP_201_CREATED, nc_res.data)

        # Emitir Nota Débito por recargo de flete $40.00
        nd_res = self.client.post(
            f"/api/v1/invoices/{orig_sale_inv.pk}/debit-note/",
            {
                "reason": "Flete adicional de entrega urgente acordado",
                "note_concept": Invoice.NoteConcept.DEBIT_CHARGE,
                "items": [
                    {
                        "description": "Transporte adicional",
                        "quantity": "1.00",
                        "unit_price": "40.00",
                    }
                ],
            },
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(nd_res.status_code, status.HTTP_201_CREATED, nd_res.data)

        # Saldo CxC neto debe ser: 600 - 100 + 40 = 540.00
        SaleSelector.attach_payment_totals([sale])
        self.assertEqual(sale._cached_payment_info["effective_total"], Decimal("540.00"))
        self.assertEqual(sale._cached_payment_info["pending_balance"], Decimal("540.00"))

        # Resumen de ajustes de la factura
        summary_res = self.client.get(
            f"/api/v1/invoices/{orig_sale_inv.pk}/adjustment-summary/",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(summary_res.status_code, status.HTTP_200_OK)
        self.assertEqual(Decimal(summary_res.data["data"]["effective_total"]), Decimal("540.00"))

        # 2. Compra por 500.00 (5 x 100.00) recibida y completada -> genera PURCHASE_INVOICE
        pur = PurchaseService.create_purchase(
            PurchaseCreateDTO(
                supplier_id=self.sup_a.pk,
                company_id=self.company_a.pk,
                issue_date=self.today,
                notes="Compra para devolución parcial",
                details=[
                    PurchaseDetailCreateDTO(
                        product_id=self.prod_a1.pk,
                        quantity=Decimal("5.00"),
                        unit_price=Decimal("100.00"),
                    )
                ],
            )
        )
        PurchaseService.confirm_purchase(pur)
        PurchaseService.receive_purchase(pur, user=self.user_a)
        PurchaseService.complete_purchase(pur)

        # Devolución parcial de compra: devolver 2 unidades (200.00)
        pur_ret = self.client.post(
            f"/api/v1/purchases/{pur.id_purchase}/partial-return/",
            {
                "items": [{"product_id": self.prod_a1.pk, "quantity": "2.00"}],
                "reason": "Unidades golpeadas en transporte del proveedor",
            },
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(pur_ret.status_code, status.HTTP_200_OK, pur_ret.data)
        self.assertEqual(
            Decimal(pur_ret.data["data"]["payable_summary"]["pending_balance"]),
            Decimal("300.00"),
        )
        # CxP selector refleja saldo neto de 300.00
        pay_qs = PurchasePayableSelector.get_payables_queryset(
            company_id=self.company_a.pk, pending_only=True
        )
        rows = PurchasePayableSelector.attach_payable_metadata(pay_qs)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]._cached_payable_info["pending_balance"], Decimal("300.00"))

        # 3. Aislamiento multiempresa: Empresa B NO puede ver ni ajustar factura/venta de Empresa A
        self.client.force_authenticate(user=self.user_b)
        cross_nc = self.client.post(
            "/api/v1/invoices/credit-notes/",
            {
                "origin_invoice_id": orig_sale_inv.pk,
                "reason": "Intento acceso cruzado entre empresas",
                "items": [
                    {"description": "Hack", "quantity": "1.00", "unit_price": "10.00"}
                ],
            },
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_b.pk),
        )
        self.assertEqual(cross_nc.status_code, status.HTTP_400_BAD_REQUEST)
        cross_ret = self.client.post(
            f"/api/v1/sales/{sale.id_sale}/partial-return/",
            {
                "items": [{"product_id": self.prod_a1.pk, "quantity": "1.00"}],
                "reason": "Intento acceso cruzado devolución",
            },
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_b.pk),
        )
        self.assertEqual(cross_ret.status_code, status.HTTP_404_NOT_FOUND)

    def test_credit_and_debit_note_templates_in_configuration(self):
        self.client.force_authenticate(user=self.user_a)
        for doc_type in (
            InvoiceTemplate.DocumentType.CREDIT_NOTE,
            InvoiceTemplate.DocumentType.DEBIT_NOTE,
        ):
            starter = self.client.get(
                f"/api/v1/invoice-templates/starter-template/?document_type={doc_type}",
                HTTP_X_COMPANY_ID=str(self.company_a.pk),
            )
            self.assertEqual(starter.status_code, status.HTTP_200_OK)
            data = starter.data["data"]
            self.assertEqual(data["document_type"], doc_type)
            self.assertIn("{{origin_invoice_number}}", data["header_content"])
            self.assertIn("{{dian_notice}}", data["footer_content"])

            preview = self.client.post(
                "/api/v1/invoice-templates/preview-draft/",
                {
                    "document_type": doc_type,
                    "name": f"Test {doc_type}",
                    "header_content": data["header_content"],
                    "body_content": data["body_content"],
                    "footer_content": data["footer_content"],
                },
                format="json",
                HTTP_X_COMPANY_ID=str(self.company_a.pk),
            )
            self.assertEqual(preview.status_code, status.HTTP_200_OK)
            self.assertIn("FAC-000001", preview.data["data"]["full_html"])

from datetime import timedelta
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.cash.dto.cash_session_dto import CashSessionCloseDto, CashSessionOpenDto
from apps.cash.models.cash_register import CashRegister
from apps.cash.models.payment import Payment
from apps.cash.services.cash_session_service import CashSessionService
from apps.categories.models.category import Category
from apps.company_info.models import CompanyInfo
from apps.core.enums import PaymentMethod, PaymentStatus
from apps.finance.models.financial_account import FinancialAccount
from apps.finance.selectors.finance_dashboard_selector import FinanceDashboardSelector
from apps.inventory.models import Inventory
from apps.invoices.models import Invoice, InvoiceTemplate
from apps.products.models import Product
from apps.purchases.dto.purchase_dto import (
    PurchaseCreateDTO,
    PurchaseDetailCreateDTO,
    PurchasePayDTO,
)
from apps.purchases.services.purchase_payment_service import PurchasePaymentService
from apps.purchases.services.purchase_service import PurchaseService
from apps.subscriptions.models import Plan
from apps.subscriptions.services.subscription_service import SubscriptionService
from apps.suppliers.models import Supplier
from apps.users.models import CompanyMembership, Role, User, UserRole


class AccountsPayableTests(TestCase):
    """
    Suite integral para Cuentas por Pagar (CxP):
    - Listado, filtros, ordenamiento, paginación y resumen.
    - Vencimientos reales sin inventar plazos arbitrarios.
    - Abonos parciales, liquidación y reversos auditables.
    - Aislamiento estricto multiempresa y control de permisos.
    """

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def setUp(self):
        cache.clear()
        self.client = APIClient()

        self.company_a = CompanyInfo.objects.create(
            business_name="Empresa A CxP S.A.S.",
            tax_id="900500001-1",
        )
        self.company_b = CompanyInfo.objects.create(
            business_name="Empresa B CxP S.A.S.",
            tax_id="900500002-2",
        )

        self.plan = Plan.objects.create(
            code="CXP_PLAN",
            name="Plan CxP",
            price=Decimal("0.00"),
            billing_cycle=Plan.BillingCycle.MONTHLY,
            max_users=10,
            max_products=1000,
            max_invoices_per_month=1000,
            enabled_modules=[
                "purchases",
                "finance",
                "cash",
                "invoices",
                "products",
                "categories",
                "suppliers",
                "inventory",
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
            role_name="cxp_full",
            permissions={
                "purchases.view": True,
                "purchases.create": True,
                "purchases.update": True,
                "finance.view": True,
                "finance.update": True,
                "cash.view": True,
                "cash.open": True,
                "cash.close": True,
            },
        )
        self.role_readonly = Role.objects.create(
            role_name="cxp_readonly",
            permissions={"purchases.view": True},
        )
        self.role_no_perm = Role.objects.create(
            role_name="cxp_none",
            permissions={"products.view": True},
        )

        self.user_a = User.objects.create_user(
            username="cxp_user_a",
            password="Password123!",
            email="cxp_a@example.com",
            document_number="80000001",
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

        self.user_readonly = User.objects.create_user(
            username="cxp_ro_a",
            password="Password123!",
            email="cxp_ro@example.com",
            document_number="80000002",
        )
        UserRole.objects.create(user=self.user_readonly, role=self.role_readonly)
        CompanyMembership.objects.create(
            user=self.user_readonly,
            company=self.company_a,
            role=self.role_readonly,
            is_active=True,
            status=CompanyMembership.MembershipStatus.ACTIVE,
        )

        self.user_no_perm = User.objects.create_user(
            username="cxp_none_a",
            password="Password123!",
            email="cxp_none@example.com",
            document_number="80000003",
        )
        UserRole.objects.create(user=self.user_no_perm, role=self.role_no_perm)
        CompanyMembership.objects.create(
            user=self.user_no_perm,
            company=self.company_a,
            role=self.role_no_perm,
            is_active=True,
            status=CompanyMembership.MembershipStatus.ACTIVE,
        )

        self.user_b = User.objects.create_user(
            username="cxp_user_b",
            password="Password123!",
            email="cxp_b@example.com",
            document_number="80000004",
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

        self.supplier_a1 = Supplier.objects.create(
            company=self.company_a,
            document_type=Supplier.DocumentType.NIT,
            document_number="900111111",
            business_name="Distribuidora Alfa S.A.S.",
        )
        self.supplier_a2 = Supplier.objects.create(
            company=self.company_a,
            document_type=Supplier.DocumentType.NIT,
            document_number="900222222",
            business_name="Importadora Beta Ltda.",
        )
        self.supplier_b1 = Supplier.objects.create(
            company=self.company_b,
            document_type=Supplier.DocumentType.NIT,
            document_number="900999999",
            business_name="Proveedor Secreto B S.A.",
        )

        cat_a = Category.objects.create(company=self.company_a, name="General A")
        cat_b = Category.objects.create(company=self.company_b, name="General B")

        self.prod_a = Product.objects.create(
            company=self.company_a,
            code="CXP-A1",
            name="Insumo A",
            category=cat_a,
            purchase_price=Decimal("100.00"),
            sale_price=Decimal("150.00"),
        )
        Inventory.objects.create(product=self.prod_a, current_stock=Decimal("0.00"))

        self.prod_b = Product.objects.create(
            company=self.company_b,
            code="CXP-B1",
            name="Insumo B",
            category=cat_b,
            purchase_price=Decimal("200.00"),
            sale_price=Decimal("300.00"),
        )
        Inventory.objects.create(product=self.prod_b, current_stock=Decimal("0.00"))

        self.template_a = InvoiceTemplate.objects.create(
            company=self.company_a,
            name="Factura Compra A",
            document_type=InvoiceTemplate.DocumentType.PURCHASE_INVOICE,
            header_content="Header",
            body_content="Body",
            footer_content="Footer",
            is_default=True,
            is_active=True,
        )

        self.bank_a = FinancialAccount.objects.create(
            company=self.company_a,
            name="Bancolombia A",
            account_type=FinancialAccount.AccountType.BANK,
            initial_balance=Decimal("10000.00"),
            current_balance=Decimal("10000.00"),
        )
        self.register_a = CashRegister.objects.create(
            company=self.company_a,
            name="Caja Principal A",
        )

        today = timezone.localdate()

        # Compra 1 (Empresa A): COMPLETED, vencida hace 10 días, abono parcial $300 de $1000
        self.pur_overdue = PurchaseService.create_purchase(
            PurchaseCreateDTO(
                supplier_id=self.supplier_a1.pk,
                company_id=self.company_a.pk,
                issue_date=today - timedelta(days=40),
                notes="Compra vencida parcial",
                details=[
                    PurchaseDetailCreateDTO(
                        product_id=self.prod_a.pk,
                        quantity=Decimal("10.00"),
                        unit_price=Decimal("100.00"),
                    )
                ],
            )
        )
        PurchaseService.confirm_purchase(self.pur_overdue)
        PurchaseService.receive_purchase(self.pur_overdue, user=self.user_a)
        PurchaseService.complete_purchase(self.pur_overdue)
        Invoice.objects.filter(purchase=self.pur_overdue).update(
            due_date=today - timedelta(days=10)
        )
        PurchasePaymentService.pay_purchase(
            self.pur_overdue.pk,
            PurchasePayDTO(
                amount=Decimal("300.00"),
                payment_method=PaymentMethod.TRANSFER,
                financial_account_id=self.bank_a.pk,
                reference="TRF-INIT",
            ),
            self.user_a,
            company_id=self.company_a.pk,
        )

        # Compra 2 (Empresa A): COMPLETED, próxima a vencer en 3 días, sin pagos ($500)
        self.pur_due_soon = PurchaseService.create_purchase(
            PurchaseCreateDTO(
                supplier_id=self.supplier_a2.pk,
                company_id=self.company_a.pk,
                issue_date=today - timedelta(days=5),
                notes="Compra próxima a vencer",
                details=[
                    PurchaseDetailCreateDTO(
                        product_id=self.prod_a.pk,
                        quantity=Decimal("5.00"),
                        unit_price=Decimal("100.00"),
                    )
                ],
            )
        )
        PurchaseService.confirm_purchase(self.pur_due_soon)
        PurchaseService.receive_purchase(self.pur_due_soon, user=self.user_a)
        PurchaseService.complete_purchase(self.pur_due_soon)
        Invoice.objects.filter(purchase=self.pur_due_soon).update(
            due_date=today + timedelta(days=3)
        )

        # Compra 3 (Empresa A): PENDING sin factura (sin due_date -> no debe inventarse vencimiento)
        self.pur_no_due = PurchaseService.create_purchase(
            PurchaseCreateDTO(
                supplier_id=self.supplier_a1.pk,
                company_id=self.company_a.pk,
                issue_date=today - timedelta(days=45),
                notes="Compra pendiente sin vencimiento",
                details=[
                    PurchaseDetailCreateDTO(
                        product_id=self.prod_a.pk,
                        quantity=Decimal("2.00"),
                        unit_price=Decimal("100.00"),
                    )
                ],
            )
        )
        PurchaseService.confirm_purchase(self.pur_no_due)

        # Compra 4 (Empresa A): DRAFT (no debe aparecer en CxP)
        self.pur_draft = PurchaseService.create_purchase(
            PurchaseCreateDTO(
                supplier_id=self.supplier_a1.pk,
                company_id=self.company_a.pk,
                issue_date=today,
                notes="Borrador",
                details=[
                    PurchaseDetailCreateDTO(
                        product_id=self.prod_a.pk,
                        quantity=Decimal("1.00"),
                        unit_price=Decimal("100.00"),
                    )
                ],
            )
        )

        # Compra 5 (Empresa A): RECEIVED y pagada 100% ($400)
        self.pur_paid = PurchaseService.create_purchase(
            PurchaseCreateDTO(
                supplier_id=self.supplier_a2.pk,
                company_id=self.company_a.pk,
                issue_date=today - timedelta(days=2),
                notes="Compra pagada",
                details=[
                    PurchaseDetailCreateDTO(
                        product_id=self.prod_a.pk,
                        quantity=Decimal("4.00"),
                        unit_price=Decimal("100.00"),
                    )
                ],
            )
        )
        PurchaseService.confirm_purchase(self.pur_paid)
        PurchaseService.receive_purchase(self.pur_paid, user=self.user_a)
        PurchasePaymentService.pay_purchase(
            self.pur_paid.pk,
            PurchasePayDTO(
                amount=Decimal("400.00"),
                payment_method=PaymentMethod.TRANSFER,
                financial_account_id=self.bank_a.pk,
                reference="TRF-PAID",
            ),
            self.user_a,
            company_id=self.company_a.pk,
        )

        # Compra B (Empresa B): aislada
        self.pur_b = PurchaseService.create_purchase(
            PurchaseCreateDTO(
                supplier_id=self.supplier_b1.pk,
                company_id=self.company_b.pk,
                issue_date=today,
                notes="Compra privada empresa B",
                details=[
                    PurchaseDetailCreateDTO(
                        product_id=self.prod_b.pk,
                        quantity=Decimal("5.00"),
                        unit_price=Decimal("200.00"),
                    )
                ],
            )
        )
        PurchaseService.confirm_purchase(self.pur_b)

    def _payables_url(self) -> str:
        return reverse("purchases-payables")

    def _summary_url(self) -> str:
        return reverse("purchases-payables-summary")

    def test_list_payables_filters_and_summary(self):
        self.client.force_authenticate(user=self.user_a)
        res = self.client.get(
            self._payables_url(),
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        data = res.data["data"]
        results = data["results"]
        ids = {row["id_purchase"] for row in results}

        # Solo compras elegibles con saldo pendiente de Empresa A (ni DRAFT, ni PAID, ni Empresa B)
        self.assertEqual(
            ids,
            {self.pur_overdue.pk, self.pur_due_soon.pk, self.pur_no_due.pk},
        )

        by_id = {row["id_purchase"]: row for row in results}
        overdue_row = by_id[self.pur_overdue.pk]
        self.assertEqual(overdue_row["financial_status"], "OVERDUE")
        self.assertTrue(overdue_row["is_overdue"])
        self.assertEqual(overdue_row["days_overdue"], 10)
        self.assertEqual(Decimal(overdue_row["total_paid"]), Decimal("300.00"))
        self.assertEqual(Decimal(overdue_row["pending_balance"]), Decimal("700.00"))

        no_due_row = by_id[self.pur_no_due.pk]
        # Sin fecha de vencimiento definida -> no inventar mora
        self.assertIsNone(no_due_row["due_date"])
        self.assertFalse(no_due_row["is_overdue"])
        self.assertEqual(no_due_row["days_overdue"], 0)
        self.assertEqual(no_due_row["financial_status"], "UNPAID")

        summary = data["summary"]
        # 700 + 500 + 200 = 1400
        self.assertEqual(Decimal(summary["total_pending"]), Decimal("1400.00"))
        self.assertEqual(Decimal(summary["total_overdue"]), Decimal("700.00"))
        self.assertEqual(Decimal(summary["due_soon_total"]), Decimal("500.00"))
        self.assertEqual(summary["due_soon_count"], 1)
        self.assertEqual(summary["suppliers_with_balance"], 2)
        self.assertEqual(summary["without_due_date_count"], 1)

        # Filtro solo vencidas
        res_overdue = self.client.get(
            f"{self._payables_url()}?overdue=true",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res_overdue.status_code, status.HTTP_200_OK)
        self.assertEqual(
            {r["id_purchase"] for r in res_overdue.data["data"]["results"]},
            {self.pur_overdue.pk},
        )

        # Filtro pagadas
        res_paid = self.client.get(
            f"{self._payables_url()}?financial_status=PAID",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res_paid.status_code, status.HTTP_200_OK)
        self.assertEqual(
            {r["id_purchase"] for r in res_paid.data["data"]["results"]},
            {self.pur_paid.pk},
        )

        # Filtro por proveedor y búsqueda
        res_supp = self.client.get(
            f"{self._payables_url()}?supplier_id={self.supplier_a2.pk}&search=Beta",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res_supp.status_code, status.HTTP_200_OK)
        self.assertEqual(
            {r["id_purchase"] for r in res_supp.data["data"]["results"]},
            {self.pur_due_soon.pk},
        )

    def test_payables_summary_endpoint_and_dashboard_consistency(self):
        self.client.force_authenticate(user=self.user_a)
        res = self.client.get(
            self._summary_url(),
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(Decimal(res.data["data"]["total_pending"]), Decimal("1400.00"))

        # Verificar coherencia exacta con FinanceDashboardSelector (incluye COMPLETED)
        dash = FinanceDashboardSelector.get_dashboard_metrics(
            company_id=self.company_a.pk
        )
        self.assertEqual(
            Decimal(dash["obligations"]["accounts_payable"]),
            Decimal("1400.00"),
        )

    def test_reverse_purchase_payment_bank_and_cash_closed_session_protection(self):
        self.client.force_authenticate(user=self.user_a)
        # 1. Reversar pago bancario de pur_overdue ($300)
        bank_before = FinancialAccount.objects.get(pk=self.bank_a.pk).current_balance
        payment = Payment.objects.filter(
            purchase=self.pur_overdue, status=PaymentStatus.COMPLETED
        ).first()
        rev_url = reverse(
            "purchases-reverse-payment",
            kwargs={"pk": self.pur_overdue.pk, "payment_id": payment.pk},
        )
        res = self.client.post(
            rev_url,
            {"reason": "Error en monto transferido al proveedor"},
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
            HTTP_IDEMPOTENCY_KEY="rev-pur-bank-001",
        )
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(Decimal(res.data["data"]["pending_balance"]), Decimal("1000.00"))

        self.bank_a.refresh_from_db()
        self.assertEqual(self.bank_a.current_balance, bank_before + Decimal("300.00"))

        # Reintento idempotente devuelve respuesta original sin duplicar
        res_dup = self.client.post(
            rev_url,
            {"reason": "Error en monto transferido al proveedor"},
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
            HTTP_IDEMPOTENCY_KEY="rev-pur-bank-001",
        )
        self.assertEqual(res_dup.status_code, status.HTTP_200_OK)
        self.assertEqual(res_dup.get("X-Idempotency-Replayed"), "true")
        self.bank_a.refresh_from_db()
        self.assertEqual(self.bank_a.current_balance, bank_before + Decimal("300.00"))

        # Doble reverso con nueva clave debe rechazarse
        res_twice = self.client.post(
            rev_url,
            {"reason": "Segundo intento no permitido"},
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
            HTTP_IDEMPOTENCY_KEY="rev-pur-bank-002",
        )
        self.assertEqual(res_twice.status_code, status.HTTP_400_BAD_REQUEST)

        # 2. Pago en efectivo en sesión abierta, luego cerrar sesión, y reversar sin mutar sesión cerrada
        session_1 = CashSessionService.open_session(
            CashSessionOpenDto(
                cash_register_id=self.register_a.pk,
                opening_balance=Decimal("1000.00"),
            ),
            self.user_a,
            company_id=self.company_a.pk,
        )
        pay_res = PurchasePaymentService.pay_purchase(
            self.pur_due_soon.pk,
            PurchasePayDTO(
                amount=Decimal("200.00"),
                payment_method=PaymentMethod.CASH,
                reference="EFECT-1",
            ),
            self.user_a,
            company_id=self.company_a.pk,
        )
        CashSessionService.close_session(
            session_1,
            CashSessionCloseDto(counted_balance=Decimal("800.00"), notes="Cierre normal"),
        )
        session_1.refresh_from_db()
        closed_expected = session_1.expected_balance

        # Abrir nueva sesión y reversar pago en efectivo anterior
        session_2 = CashSessionService.open_session(
            CashSessionOpenDto(
                cash_register_id=self.register_a.pk,
                opening_balance=Decimal("500.00"),
            ),
            self.user_a,
            company_id=self.company_a.pk,
        )
        rev_cash = PurchasePaymentService.reverse_purchase_payment(
            purchase_id=self.pur_due_soon.pk,
            payment_id=pay_res["payment_id"],
            reason="Proveedor devolvió efectivo por cambio de factura",
            user=self.user_a,
            company_id=self.company_a.pk,
        )
        self.assertEqual(Decimal(rev_cash["pending_balance"]), Decimal("500.00"))
        session_1.refresh_from_db()
        session_2.refresh_from_db()
        self.assertEqual(session_1.expected_balance, closed_expected)
        self.assertEqual(session_2.expected_balance, Decimal("700.00"))

    def test_multitenant_isolation_and_permissions(self):
        # Empresa B solo ve su compra B y no las de A
        self.client.force_authenticate(user=self.user_b)
        res_b = self.client.get(
            self._payables_url(),
            HTTP_X_COMPANY_ID=str(self.company_b.pk),
        )
        self.assertEqual(res_b.status_code, status.HTTP_200_OK)
        self.assertEqual(
            {r["id_purchase"] for r in res_b.data["data"]["results"]},
            {self.pur_b.pk},
        )

        # Empresa B no puede reversar un pago de Empresa A
        payment_a = Payment.objects.filter(
            purchase=self.pur_overdue, status=PaymentStatus.COMPLETED
        ).first()
        rev_a_url = reverse(
            "purchases-reverse-payment",
            kwargs={"pk": self.pur_overdue.pk, "payment_id": payment_a.pk},
        )
        res_cross = self.client.post(
            rev_a_url,
            {"reason": "Intento de acceso cruzado"},
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_b.pk),
        )
        self.assertEqual(res_cross.status_code, status.HTTP_404_NOT_FOUND)

        # Usuario sin permiso no puede consultar payables
        self.client.force_authenticate(user=self.user_no_perm)
        res_denied = self.client.get(
            self._payables_url(),
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res_denied.status_code, status.HTTP_403_FORBIDDEN)

        # Usuario solo lectura puede ver payables, pero no reversar
        self.client.force_authenticate(user=self.user_readonly)
        res_ro = self.client.get(
            self._payables_url(),
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res_ro.status_code, status.HTTP_200_OK)
        res_ro_rev = self.client.post(
            rev_a_url,
            {"reason": "Solo lectura intentando reversar"},
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res_ro_rev.status_code, status.HTTP_403_FORBIDDEN)

"""
Suite de pruebas QA para validar las mejoras transversales de arquitectura,
idempotencia universal HTTP, aislamiento multi-tenant en servicios/permisos,
optimización de consultas y seguridad en endpoints públicos.
"""

from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from rest_framework import status
from rest_framework.test import APIClient

from apps.cash.models import CashRegister, CashSession
from apps.categories.models import Category
from apps.company_info.models import CompanyInfo
from apps.core.enums import PaymentMethod
from apps.core.models import IdempotencyKey
from apps.core.permissions.base_permission import BaseRolePermission
from apps.core.security.registry import SecurityRegistry
from apps.core.security.services.dashboard_metrics_service import (
    DashboardMetricsService,
)
from apps.core.services.base_service import BaseService
from apps.core.services.idempotency_service import IdempotencyService
from apps.customers.models import Customer
from apps.finance.models import FinancialAccount, FinancialReconciliation
from apps.inventory.models import Inventory
from apps.invoices.models import Invoice, InvoiceTemplate
from apps.products.models import Product
from apps.purchases.models import Purchase, PurchaseDetail
from apps.sales.models import Sale
from apps.subscriptions.models import Plan
from apps.subscriptions.services.subscription_service import SubscriptionService
from apps.suppliers.models import Supplier
from apps.users.models import CompanyMembership, Role, UserRole

User = get_user_model()


class _DummyProductsViewPermission(BaseRolePermission):
    required_permission = "products.view"


class EnterpriseHardeningQATestSuite(TestCase):
    """Pruebas integrales de idempotencia transversal, SOLID, N+1 y seguridad."""

    def setUp(self):
        cache.clear()
        self.all_perms = {
            code: True for code in SecurityRegistry.get_all_permission_codes()
        }
        self.all_modules = [mod.module_id for mod in SecurityRegistry.get_all_modules()]
        self.plan_basic = Plan.objects.create(
            code="BASIC_QA",
            name="Plan Básico QA",
            price=Decimal("49.00"),
            billing_cycle=Plan.BillingCycle.MONTHLY,
            max_users=20,
            max_products=500,
            max_invoices_per_month=500,
            enabled_modules=self.all_modules,
            is_active=True,
        )
        self.plan_pro = Plan.objects.create(
            code="PRO_QA",
            name="Plan Pro QA",
            price=Decimal("99.00"),
            billing_cycle=Plan.BillingCycle.MONTHLY,
            max_users=100,
            max_products=5000,
            max_invoices_per_month=5000,
            enabled_modules=self.all_modules,
            is_active=True,
        )

        self.company_a = CompanyInfo.objects.create(
            business_name="Empresa QA Alfa",
            trade_name="QA Alfa",
            tax_id="900555111-1",
            is_active=True,
        )
        self.company_b = CompanyInfo.objects.create(
            business_name="Empresa QA Beta",
            trade_name="QA Beta",
            tax_id="900555222-2",
            is_active=True,
        )

        SubscriptionService.assign_or_renew_plan(
            self.company_a, self.plan_basic, duration_days=90
        )
        SubscriptionService.assign_or_renew_plan(
            self.company_b, self.plan_basic, duration_days=90
        )

        self.role_a = Role.objects.create(
            company=self.company_a,
            role_name="ADMIN",
            permissions=self.all_perms,
        )
        self.role_b = Role.objects.create(
            company=self.company_b,
            role_name="ADMIN",
            permissions={"customers.view": True},
        )

        self.user_a = User.objects.create_user(
            username="qa_alfa",
            password="Password123!",
            email="qa_alfa@example.com",
            document_number="7001001",
        )
        UserRole.objects.create(user=self.user_a, role=self.role_a)
        CompanyMembership.objects.create(
            user=self.user_a,
            company=self.company_a,
            role=self.role_a,
            is_owner=True,
            is_active=True,
            status=CompanyMembership.MembershipStatus.ACTIVE,
        )

        self.client_a = APIClient()
        self.client_a.force_authenticate(user=self.user_a)
        self.client_a.credentials(HTTP_X_COMPANY_ID=str(self.company_a.pk))

        self.cat_a = Category.objects.create(
            company=self.company_a, name="Cat QA Alfa", is_active=True
        )
        self.prod_a = Product.objects.create(
            company=self.company_a,
            code="QA-PROD-A",
            name="Producto QA Alfa",
            category=self.cat_a,
            purchase_price=Decimal("50.00"),
            sale_price=Decimal("100.00"),
        )
        self.inv_a = Inventory.objects.create(
            product=self.prod_a,
            current_stock=Decimal("30.00"),
            minimum_stock=Decimal("2.00"),
        )

        self.cat_b = Category.objects.create(
            company=self.company_b, name="Cat QA Beta", is_active=True
        )
        self.prod_b = Product.objects.create(
            company=self.company_b,
            code="QA-PROD-B",
            name="Producto QA Beta",
            category=self.cat_b,
            purchase_price=Decimal("60.00"),
            sale_price=Decimal("120.00"),
        )
        self.inv_b = Inventory.objects.create(
            product=self.prod_b,
            current_stock=Decimal("10.00"),
            minimum_stock=Decimal("1.00"),
        )

        self.cust_a = Customer.objects.create(
            company=self.company_a,
            document_type=Customer.DocumentType.CC,
            document_number="88881111",
            first_name="Cliente",
            last_name="QA",
        )
        self.sup_a = Supplier.objects.create(
            company=self.company_a,
            document_type=Supplier.DocumentType.NIT,
            document_number="800555666-1",
            business_name="Proveedor QA",
        )
        self.acc_a = FinancialAccount.objects.create(
            company=self.company_a,
            name="Cuenta QA",
            account_type=FinancialAccount.AccountType.BANK,
            initial_balance=Decimal("1000.00"),
            current_balance=Decimal("1000.00"),
        )

    def test_universal_http_idempotency_across_base_viewsets(self):
        """
        BaseViewSet aplica idempotencia automática por Idempotency-Key en POST/PATCH
        sin implementación manual por endpoint (ej. cajas y clientes).
        """
        cash_url = reverse("cash-register-list")
        cash_payload = {"name": "Caja Idempotente", "description": "Caja POS 1"}

        res1 = self.client_a.post(
            cash_url,
            cash_payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY="cash-reg-create-1",
        )
        self.assertEqual(res1.status_code, status.HTTP_201_CREATED)
        self.assertEqual(res1.headers.get("X-Idempotency-Key"), "cash-reg-create-1")

        res2 = self.client_a.post(
            cash_url,
            cash_payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY="cash-reg-create-1",
        )
        self.assertEqual(res2.status_code, status.HTTP_201_CREATED)
        self.assertEqual(res2.headers.get("X-Idempotency-Replayed"), "true")
        self.assertEqual(
            CashRegister.objects.filter(
                company=self.company_a, name="Caja Idempotente"
            ).count(),
            1,
        )

        res_conflict = self.client_a.post(
            cash_url,
            {"name": "Caja Diferente", "description": "Otro"},
            format="json",
            HTTP_IDEMPOTENCY_KEY="cash-reg-create-1",
        )
        self.assertEqual(res_conflict.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(res_conflict.data["code"], "IDEMPOTENCY_CONFLICT")

        cust_url = reverse("customers-list")
        cust_payload = {
            "document_type": Customer.DocumentType.CC,
            "document_number": "77776666",
            "first_name": "Nuevo",
            "last_name": "Idempotente",
        }
        c1 = self.client_a.post(
            cust_url,
            cust_payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY="cust-create-1",
        )
        c2 = self.client_a.post(
            cust_url,
            cust_payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY="cust-create-1",
        )
        self.assertEqual(c1.status_code, status.HTTP_201_CREATED)
        self.assertEqual(c2.status_code, status.HTTP_201_CREATED)
        self.assertEqual(c2.headers.get("X-Idempotency-Replayed"), "true")
        self.assertEqual(
            Customer.objects.filter(
                company=self.company_a, document_number="77776666"
            ).count(),
            1,
        )

    def test_explicit_idempotency_on_purchase_confirm_reconciliation_and_subscription(
        self,
    ):
        """
        PurchaseViewSet.confirm, FinancialReconciliationViewSet.{create,close}
        y SubscriptionViewSet.change_plan responden idempotentemente ante reintentos.
        """
        purchase = Purchase.objects.create(
            company=self.company_a,
            supplier=self.sup_a,
            issue_date=timezone.localdate(),
            status=Purchase.Status.DRAFT,
            subtotal=Decimal("100.00"),
            total=Decimal("100.00"),
        )
        PurchaseDetail.objects.create(
            purchase=purchase,
            product=self.prod_a,
            quantity=Decimal("2.00"),
            unit_price=Decimal("50.00"),
            subtotal=Decimal("100.00"),
        )

        confirm_url = reverse("purchases-confirm", kwargs={"pk": purchase.pk})
        p1 = self.client_a.post(
            confirm_url, {}, format="json", HTTP_IDEMPOTENCY_KEY="purch-confirm-1"
        )
        p2 = self.client_a.post(
            confirm_url, {}, format="json", HTTP_IDEMPOTENCY_KEY="purch-confirm-1"
        )
        self.assertEqual(p1.status_code, status.HTTP_200_OK)
        self.assertEqual(p2.status_code, status.HTTP_200_OK)
        self.assertEqual(p2.headers.get("X-Idempotency-Replayed"), "true")
        purchase.refresh_from_db()
        self.assertEqual(purchase.status, Purchase.Status.PENDING)

        recon_url = reverse("financial-reconciliations-list")
        today = str(timezone.localdate())
        recon_payload = {
            "account_id": self.acc_a.pk,
            "start_date": today,
            "end_date": today,
            "statement_balance": "1000.00",
            "notes": "Cierre QA",
        }
        r1 = self.client_a.post(
            recon_url,
            recon_payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY="recon-create-1",
        )
        r2 = self.client_a.post(
            recon_url,
            recon_payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY="recon-create-1",
        )
        self.assertEqual(r1.status_code, status.HTTP_201_CREATED)
        self.assertEqual(r2.status_code, status.HTTP_201_CREATED)
        self.assertEqual(r2.headers.get("X-Idempotency-Replayed"), "true")
        recon_id = r1.data["data"]["id_reconciliation"]
        self.assertEqual(
            FinancialReconciliation.objects.filter(
                account__company=self.company_a
            ).count(),
            1,
        )

        close_url = reverse("financial-reconciliations-close", kwargs={"pk": recon_id})
        rc1 = self.client_a.post(
            close_url, {}, format="json", HTTP_IDEMPOTENCY_KEY="recon-close-1"
        )
        rc2 = self.client_a.post(
            close_url, {}, format="json", HTTP_IDEMPOTENCY_KEY="recon-close-1"
        )
        self.assertEqual(rc1.status_code, status.HTTP_200_OK)
        self.assertEqual(rc2.status_code, status.HTTP_200_OK)
        self.assertEqual(rc2.headers.get("X-Idempotency-Replayed"), "true")

        change_plan_url = reverse("subscription-change-plan")
        sp1 = self.client_a.post(
            change_plan_url,
            {"plan_code": self.plan_pro.code},
            format="json",
            HTTP_IDEMPOTENCY_KEY="sub-change-1",
        )
        sp2 = self.client_a.post(
            change_plan_url,
            {"plan_code": self.plan_pro.code},
            format="json",
            HTTP_IDEMPOTENCY_KEY="sub-change-1",
        )
        self.assertEqual(sp1.status_code, status.HTTP_200_OK)
        self.assertEqual(sp2.status_code, status.HTTP_200_OK)
        self.assertEqual(sp2.headers.get("X-Idempotency-Replayed"), "true")

    def test_quick_sale_requires_idempotency_and_avoids_double_lock(self):
        """
        quick-sale exige Idempotency-Key (400 si falta) y evita doble bloqueo
        cuando tanto BaseViewSet como SaleViewSet coordinan el encabezado.
        """
        reg = CashRegister.objects.create(company=self.company_a, name="Caja POS QA")
        CashSession.objects.create(
            company=self.company_a,
            cash_register=reg,
            user=self.user_a,
            opening_balance=Decimal("100.00"),
            expected_balance=Decimal("100.00"),
            status=CashSession.SessionStatus.OPEN,
        )
        quick_url = reverse("sales-quick-sale")
        payload = {
            "customer_id": self.cust_a.pk,
            "payment_method": PaymentMethod.TRANSFER,
            "generate_invoice": False,
            "details": [{"product_id": self.prod_a.pk, "quantity": "2.00"}],
        }

        missing = self.client_a.post(quick_url, payload, format="json")
        self.assertEqual(missing.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(missing.data["code"], "IDEMPOTENCY_KEY_REQUIRED")

        ok1 = self.client_a.post(
            quick_url,
            payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY="qs-qa-001",
        )
        ok2 = self.client_a.post(
            quick_url,
            payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY="qs-qa-001",
        )
        self.assertEqual(ok1.status_code, status.HTTP_201_CREATED)
        self.assertEqual(ok2.status_code, status.HTTP_201_CREATED)
        self.assertEqual(ok2.headers.get("X-Idempotency-Replayed"), "true")
        self.assertEqual(Sale.objects.filter(company=self.company_a).count(), 1)
        self.assertEqual(
            IdempotencyKey.objects.filter(
                company_scope=str(self.company_a.pk),
                idempotency_key="qs-qa-001",
            ).count(),
            1,
        )
        self.inv_a.refresh_from_db()
        self.assertEqual(self.inv_a.current_stock, Decimal("28.00"))

    def test_idempotency_hash_handles_uploaded_files_safely(self):
        """build_request_hash soporta UploadedFile sin TypeError en cargas multipart."""
        rf = RequestFactory()
        f1 = SimpleUploadedFile("logo.png", b"png-bytes-1", content_type="image/png")
        f2 = SimpleUploadedFile(
            "logo.png", b"png-bytes-1-diff", content_type="image/png"
        )

        req1 = rf.post("/api/v1/company-info/", {"trade_name": "X", "logo": f1})
        req1.data = {"trade_name": "X", "logo": f1}
        req2 = rf.post("/api/v1/company-info/", {"trade_name": "X", "logo": f2})
        req2.data = {"trade_name": "X", "logo": f2}

        h1 = IdempotencyService.build_request_hash(
            request=req1, company_scope=str(self.company_a.pk)
        )
        h2 = IdempotencyService.build_request_hash(
            request=req2, company_scope=str(self.company_a.pk)
        )
        self.assertIsInstance(h1, str)
        self.assertEqual(len(h1), 64)
        self.assertNotEqual(h1, h2)

    def test_base_service_rejects_indirect_cross_tenant_fk(self):
        """
        BaseService.validate_cross_tenant_integrity delega en ensure_belongs_to_company
        y bloquea entidades sin company_id directo (ej. Inventory perteneciente a otra empresa).
        """
        svc = BaseService(Inventory)
        with self.assertRaises(DjangoValidationError) as ctx:
            svc.validate_cross_tenant_integrity(
                {"inventory": self.inv_b},
                self.company_a.pk,
            )
        self.assertIn("otra empresa", str(ctx.exception))

    def test_base_role_permission_respects_company_context(self):
        """BaseRolePermission propaga company_id al verificar permisos en PermissionService."""
        multi = User.objects.create_user(
            username="perm_multi",
            password="Password123!",
            email="perm_multi@example.com",
            document_number="7009999",
        )
        CompanyMembership.objects.create(
            user=multi,
            company=self.company_a,
            role=self.role_a,
            is_active=True,
            status=CompanyMembership.MembershipStatus.ACTIVE,
        )
        CompanyMembership.objects.create(
            user=multi,
            company=self.company_b,
            role=self.role_b,
            is_active=True,
            status=CompanyMembership.MembershipStatus.ACTIVE,
        )
        perm = _DummyProductsViewPermission()
        rf = RequestFactory()

        req_a = rf.get("/api/v1/products/")
        req_a.user = multi
        req_a.company = self.company_a
        req_a.company_id = self.company_a.pk
        self.assertTrue(perm.has_permission(req_a, None))

        req_b = rf.get("/api/v1/products/")
        req_b.user = multi
        req_b.company = self.company_b
        req_b.company_id = self.company_b.pk
        self.assertFalse(perm.has_permission(req_b, None))

    def test_dashboard_latest_sales_avoids_n_plus_one_queries(self):
        """latest_sales usa Exists en una sola consulta en lugar de N+1 por venta."""
        tmpl = InvoiceTemplate.objects.create(
            company=self.company_a,
            name="Plantilla QA Factura",
            document_type=Invoice.DocumentType.SALE_INVOICE,
            is_default=True,
            is_active=True,
            body_content="<html><body>{{ invoice_number }}</body></html>",
        )
        for idx in range(5):
            sale = Sale.objects.create(
                company=self.company_a,
                user=self.user_a,
                customer=self.cust_a,
                sale_number=f"QA-S-{idx}",
                status=Sale.SaleStatus.COMPLETED,
                payment_method=PaymentMethod.CASH,
                subtotal=Decimal("100.00"),
                total=Decimal("100.00"),
            )
            if idx % 2 == 0:
                Invoice.objects.create(
                    company=self.company_a,
                    template=tmpl,
                    sale=sale,
                    invoice_number=f"QA-FAC-{idx}",
                    document_type=Invoice.DocumentType.SALE_INVOICE,
                    status=Invoice.Status.ISSUED,
                    subtotal=Decimal("100.00"),
                    total=Decimal("100.00"),
                )

        cache.clear()
        with CaptureQueriesContext(connection) as ctx:
            metrics = DashboardMetricsService.get_metrics(
                ["latest_sales"], company_id=self.company_a.pk
            )
        latest_widget = next(m for m in metrics if m["code"] == "latest_sales")
        rows = latest_widget["value"]
        self.assertEqual(len(rows), 5)
        tipos = {row["tipo"] for row in rows}
        self.assertIn("Factura", tipos)
        self.assertIn("POS", tipos)
        # Antes ejecutaba 1 SELECT sales + 5 SELECT EXISTS invoices (N+1);
        # ahora usa Exists() embebido en 1 sola consulta a sales.
        invoice_queries = [
            q["sql"] for q in ctx.captured_queries if "invoices" in q["sql"].lower()
        ]
        self.assertEqual(len(invoice_queries), 1)
        self.assertIn("EXISTS", invoice_queries[0].upper())

    def test_activate_account_one_time_token_and_validation(self):
        """AuthActivateAccountView activa cuenta una sola vez y rechaza reuso de token."""
        user = User.objects.create_user(
            username="pending_owner",
            password="TempUnusable99!",
            email="pending@example.com",
            document_number="7008888",
            is_active=True,
        )
        uidb64 = urlsafe_base64_encode(force_bytes(user.pk))
        token = default_token_generator.make_token(user)
        url = reverse("auth-activate-account")
        anon = APIClient()

        res = anon.post(
            url,
            {
                "uidb64": uidb64,
                "token": token,
                "new_password": "NewStrongPassword#2026",
            },
            format="json",
        )
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(res.data["code"], "ACCOUNT_ACTIVATED")

        # Reintentar con el mismo token debe fallar porque la contraseña cambió
        with patch.object(type(res), "status_code", getattr(res, "status_code", 200)):
            replay = anon.post(
                url,
                {
                    "uidb64": uidb64,
                    "token": token,
                    "new_password": "AnotherPassword#2026",
                },
                format="json",
            )
        self.assertEqual(replay.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("inválido", str(replay.data).lower())

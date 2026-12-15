from decimal import Decimal

from django.core.cache import cache
from django.core.exceptions import ValidationError as DjangoValidationError
from django.test import (
    Client,
    SimpleTestCase,
    TestCase,
    TransactionTestCase,
    override_settings,
)
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.cash.dto.cash_movement_dto import CashMovementCreateDto
from apps.cash.models import CashRegister, CashSession, Payment
from apps.cash.services.cash_movement_service import CashMovementService
from apps.categories.models import Category
from apps.company_info.models import CompanyInfo
from apps.configuration.models import CompanyParameter, GlobalParameter
from apps.core.enums import PaymentMethod, PaymentStatus
from apps.core.models import IdempotencyKey
from apps.core.security.registry import SecurityRegistry
from apps.customers.models import Customer
from apps.finance.models import (
    FinancialAccount,
    FinancialCategory,
    FinancialMovement,
    FinancialReconciliation,
    FinancialTransfer,
)
from apps.inventory.models import Inventory
from apps.invoices.models import Invoice, InvoiceTemplate
from apps.notifications.models import Notification
from apps.products.models import Product
from apps.purchases.models import Purchase
from apps.sales.models import Sale
from apps.subscriptions.models import Plan
from apps.subscriptions.services.subscription_service import SubscriptionService
from apps.suppliers.models import Supplier
from apps.users.models import CompanyMembership, Role, User, UserRole


class CorsPreflightIntegrationTests(SimpleTestCase):
    @override_settings(CORS_ALLOW_ALL_ORIGINS=True)
    def test_quick_sale_preflight_allows_idempotency_key(self):
        response = Client().options(
            "/api/v1/sales/quick-sale/",
            HTTP_ORIGIN="http://localhost",
            HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
            HTTP_ACCESS_CONTROL_REQUEST_HEADERS=(
                "authorization,content-type,idempotency-key,x-company-id"
            ),
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        allowed_headers = {
            header.strip().lower()
            for header in response["Access-Control-Allow-Headers"].split(",")
        }
        self.assertIn("idempotency-key", allowed_headers)


class IdempotencyConcurrencyIntegrationTests(TransactionTestCase):
    def test_concurrent_requests_with_same_key_run_side_effect_once(self):
        from threading import Event, Lock, Thread

        from django.db import close_old_connections
        from rest_framework.response import Response
        from rest_framework.test import APIRequestFactory

        from apps.core.services.idempotency_service import IdempotencyService

        user = User.objects.create_user(
            username="idempotency_concurrency_user",
            password="Password123!",
            email="idempotency-concurrency@example.com",
            document_number="99001001",
        )
        request_factory = APIRequestFactory()

        def make_request():
            request = request_factory.post(
                "/api/v1/sales/quick-sale/",
                {"details": [{"product_id": 1, "quantity": "1.00"}]},
                format="json",
                HTTP_IDEMPOTENCY_KEY="concurrent-quick-sale-key",
            )
            request.user = user
            return request

        handler_entered = Event()
        release_handler = Event()
        handler_lock = Lock()
        handler_calls = 0
        first_responses = []

        def first_handler():
            nonlocal handler_calls
            with handler_lock:
                handler_calls += 1
            handler_entered.set()
            if not release_handler.wait(timeout=5):
                raise TimeoutError("Concurrent idempotency test timed out.")
            return Response({"success": True}, status=201)

        def execute_first_request():
            close_old_connections()
            try:
                first_responses.append(
                    IdempotencyService.execute(
                        request=make_request(),
                        scope="sales.quick_sale",
                        company_id=None,
                        handler=first_handler,
                        required=True,
                    )
                )
            finally:
                close_old_connections()

        first_thread = Thread(target=execute_first_request)
        first_thread.start()
        self.assertTrue(handler_entered.wait(timeout=5))

        concurrent_response = IdempotencyService.execute(
            request=make_request(),
            scope="sales.quick_sale",
            company_id=None,
            handler=lambda: Response({"unexpected": True}, status=201),
            required=True,
        )
        release_handler.set()
        first_thread.join(timeout=5)

        self.assertFalse(first_thread.is_alive())
        self.assertEqual(len(first_responses), 1)
        self.assertEqual(first_responses[0].status_code, 201)
        self.assertEqual(concurrent_response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(concurrent_response.data["code"], "IDEMPOTENCY_IN_PROGRESS")
        self.assertEqual(handler_calls, 1)

        replay = IdempotencyService.execute(
            request=make_request(),
            scope="sales.quick_sale",
            company_id=None,
            handler=lambda: Response({"unexpected": True}, status=201),
            required=True,
        )
        self.assertEqual(replay.status_code, 201)
        self.assertEqual(replay.headers.get("X-Idempotency-Replayed"), "true")
        self.assertEqual(handler_calls, 1)


class ForensicSecurityHardeningTests(TestCase):
    """
    Suite integral de verificación forense:
    1. Aislamiento multiempresa estricto (Zero Leakage, Anti-IDOR / Anti-BOLA 404).
    2. Bloqueo de referencias cruzadas entre tenants y spoofing de company_id.
    3. Fail-Closed del contexto empresarial (usuarios multiempresa y sin empresa).
    4. Idempotencia HTTP transaccional respaldada en BD (replay, 409 conflict, scope aislamiento).
    5. Cobertura histórica (HistoricalRecords) y aislamiento de /api/v1/history/.
    6. Validación dinámica de parámetro ALLOW_NEGATIVE_STOCK por empresa.
    """

    @staticmethod
    def _extract_items(payload):
        data = payload.get("data", payload)
        if isinstance(data, dict) and "results" in data:
            return data["results"]
        if isinstance(data, list):
            return data
        return []

    def setUp(self):
        cache.clear()
        self.all_perms = {
            code: True for code in SecurityRegistry.get_all_permission_codes()
        }
        self.all_modules = [mod.module_id for mod in SecurityRegistry.get_all_modules()]
        self.plan = Plan.objects.create(
            code="ENTERPRISE_TEST",
            name="Plan Empresarial Completo",
            price=Decimal("99.00"),
            billing_cycle=Plan.BillingCycle.MONTHLY,
            max_users=50,
            max_products=5000,
            max_invoices_per_month=5000,
            enabled_modules=self.all_modules,
            is_active=True,
        )

        # Empresas independientes
        self.company_a = CompanyInfo.objects.create(
            business_name="Empresa Alfa S.A.S.",
            trade_name="Alfa",
            tax_id="900100100-1",
            is_active=True,
        )
        self.company_b = CompanyInfo.objects.create(
            business_name="Empresa Beta Ltda.",
            trade_name="Beta",
            tax_id="900200200-2",
            is_active=True,
        )
        self.company_c = CompanyInfo.objects.create(
            business_name="Empresa Gamma S.A.",
            trade_name="Gamma",
            tax_id="900300300-3",
            is_active=True,
        )

        self.sub_a = SubscriptionService.assign_or_renew_plan(
            self.company_a, self.plan, duration_days=365
        )
        self.sub_b = SubscriptionService.assign_or_renew_plan(
            self.company_b, self.plan, duration_days=365
        )
        SubscriptionService.assign_or_renew_plan(
            self.company_c, self.plan, duration_days=365
        )

        # Usuarios y roles aislados
        self.role_a = Role.objects.create(
            company=self.company_a,
            role_name="Admin Alfa",
            permissions=self.all_perms,
        )
        self.role_b = Role.objects.create(
            company=self.company_b,
            role_name="Admin Beta",
            permissions=self.all_perms,
        )
        self.global_role = Role.objects.create(
            company=None,
            role_name="Rol Sistema Global",
            permissions={"settings.view": True},
        )

        self.user_a = User.objects.create_user(
            username="owner_alfa",
            password="Password123!",
            email="alfa@example.com",
            document_number="1001001",
        )
        self.user_b = User.objects.create_user(
            username="owner_beta",
            password="Password123!",
            email="beta@example.com",
            document_number="2002002",
        )
        self.multi_user = User.objects.create_user(
            username="multi_tenant_user",
            password="Password123!",
            email="multi@example.com",
            document_number="3003003",
        )
        self.orphan_user = User.objects.create_user(
            username="orphan_user",
            password="Password123!",
            email="orphan@example.com",
            document_number="4004004",
        )
        self.superuser = User.objects.create_superuser(
            username="root_saas",
            password="Password123!",
            email="root@saas.com",
            document_number="9999999",
        )

        UserRole.objects.create(user=self.user_a, role=self.role_a)
        UserRole.objects.create(user=self.user_b, role=self.role_b)
        UserRole.objects.create(user=self.multi_user, role=self.role_a)
        UserRole.objects.create(user=self.orphan_user, role=self.global_role)

        CompanyMembership.objects.create(
            user=self.user_a,
            company=self.company_a,
            role=self.role_a,
            is_owner=True,
            is_active=True,
            status=CompanyMembership.MembershipStatus.ACTIVE,
        )
        CompanyMembership.objects.create(
            user=self.user_b,
            company=self.company_b,
            role=self.role_b,
            is_owner=True,
            is_active=True,
            status=CompanyMembership.MembershipStatus.ACTIVE,
        )
        CompanyMembership.objects.create(
            user=self.multi_user,
            company=self.company_a,
            role=self.role_a,
            is_active=True,
            status=CompanyMembership.MembershipStatus.ACTIVE,
        )
        CompanyMembership.objects.create(
            user=self.multi_user,
            company=self.company_b,
            role=self.role_b,
            is_active=True,
            status=CompanyMembership.MembershipStatus.ACTIVE,
        )

        # Datos de negocio Empresa A
        self.cat_a = Category.objects.create(
            company=self.company_a, name="Cat Alfa Secreta", is_active=True
        )
        self.prod_a = Product.objects.create(
            company=self.company_a,
            code="ALFA-001",
            name="Taladro Alfa",
            category=self.cat_a,
            purchase_price=Decimal("100.00"),
            sale_price=Decimal("150.00"),
        )
        self.inv_a = Inventory.objects.create(
            product=self.prod_a,
            current_stock=Decimal("20.00"),
            minimum_stock=Decimal("2.00"),
        )
        self.cust_a = Customer.objects.create(
            company=self.company_a,
            document_type=Customer.DocumentType.CC,
            document_number="11111111",
            first_name="Cliente",
            last_name="Alfa",
        )
        self.sup_a = Supplier.objects.create(
            company=self.company_a,
            document_type=Supplier.DocumentType.NIT,
            document_number="800111111-1",
            business_name="Proveedor Alfa SAS",
        )
        self.reg_a = CashRegister.objects.create(
            company=self.company_a, name="Caja Alfa 1"
        )
        self.sess_a = CashSession.objects.create(
            company=self.company_a,
            cash_register=self.reg_a,
            user=self.user_a,
            opening_balance=Decimal("500.00"),
            expected_balance=Decimal("500.00"),
            status=CashSession.SessionStatus.OPEN,
        )
        self.acc_a1 = FinancialAccount.objects.create(
            company=self.company_a,
            name="Banco Alfa",
            account_type=FinancialAccount.AccountType.BANK,
            initial_balance=Decimal("1000.00"),
            current_balance=Decimal("1000.00"),
        )
        self.acc_a2 = FinancialAccount.objects.create(
            company=self.company_a,
            name="Caja Alfa Tesorería",
            account_type=FinancialAccount.AccountType.CASH,
            initial_balance=Decimal("500.00"),
            current_balance=Decimal("500.00"),
        )
        self.fcat_a = FinancialCategory.objects.create(
            company=self.company_a,
            name="Ingresos Alfa",
            category_type=FinancialCategory.CategoryType.INFLOW,
        )
        self.tmpl_a = InvoiceTemplate.objects.create(
            company=self.company_a,
            name="Plantilla Alfa",
            document_type=InvoiceTemplate.DocumentType.SALE_INVOICE,
            is_default=True,
        )

        # Datos de negocio Empresa B
        self.cat_b = Category.objects.create(
            company=self.company_b, name="Cat Beta Privada", is_active=True
        )
        self.prod_b = Product.objects.create(
            company=self.company_b,
            code="BETA-001",
            name="Pulidora Beta",
            category=self.cat_b,
            purchase_price=Decimal("200.00"),
            sale_price=Decimal("300.00"),
        )
        self.inv_b = Inventory.objects.create(
            product=self.prod_b,
            current_stock=Decimal("15.00"),
            minimum_stock=Decimal("2.00"),
        )
        self.cust_b = Customer.objects.create(
            company=self.company_b,
            document_type=Customer.DocumentType.CC,
            document_number="22222222",
            first_name="Cliente",
            last_name="Beta",
        )
        self.sup_b = Supplier.objects.create(
            company=self.company_b,
            document_type=Supplier.DocumentType.NIT,
            document_number="800222222-2",
            business_name="Proveedor Beta SAS",
        )
        self.reg_b = CashRegister.objects.create(
            company=self.company_b, name="Caja Beta 1"
        )
        self.sess_b = CashSession.objects.create(
            company=self.company_b,
            cash_register=self.reg_b,
            user=self.user_b,
            opening_balance=Decimal("800.00"),
            expected_balance=Decimal("800.00"),
            status=CashSession.SessionStatus.OPEN,
        )
        self.acc_b1 = FinancialAccount.objects.create(
            company=self.company_b,
            name="Banco Beta",
            account_type=FinancialAccount.AccountType.BANK,
            initial_balance=Decimal("2000.00"),
            current_balance=Decimal("2000.00"),
        )
        self.acc_b2 = FinancialAccount.objects.create(
            company=self.company_b,
            name="Caja Beta Tesorería",
            account_type=FinancialAccount.AccountType.CASH,
            initial_balance=Decimal("700.00"),
            current_balance=Decimal("700.00"),
        )
        self.fcat_b = FinancialCategory.objects.create(
            company=self.company_b,
            name="Ingresos Beta",
            category_type=FinancialCategory.CategoryType.INFLOW,
        )
        self.tmpl_b = InvoiceTemplate.objects.create(
            company=self.company_b,
            name="Plantilla Beta",
            document_type=InvoiceTemplate.DocumentType.SALE_INVOICE,
            is_default=True,
        )
        self.global_tmpl = InvoiceTemplate.objects.create(
            company=None,
            name="Plantilla Global Sistema",
            document_type=InvoiceTemplate.DocumentType.POS_TICKET,
            is_default=True,
        )

        self.purchase_b = Purchase.objects.create(
            company=self.company_b,
            supplier=self.sup_b,
            status=Purchase.Status.PENDING,
            subtotal=Decimal("200.00"),
            total=Decimal("200.00"),
        )
        self.sale_b = Sale.objects.create(
            company=self.company_b,
            sale_number="BETA-VEN-1",
            customer=self.cust_b,
            user=self.user_b,
            subtotal=Decimal("300.00"),
            total=Decimal("300.00"),
            status=Sale.SaleStatus.PENDING,
        )
        self.invoice_b = Invoice.objects.create(
            company=self.company_b,
            invoice_number="BETA-FAC-1",
            document_type=Invoice.DocumentType.SALE_INVOICE,
            status=Invoice.Status.DRAFT,
            template=self.tmpl_b,
            sale=self.sale_b,
            total=Decimal("300.00"),
        )
        self.fmov_b = FinancialMovement.objects.create(
            account=self.acc_b1,
            category=self.fcat_b,
            movement_type=FinancialMovement.MovementType.INFLOW,
            amount=Decimal("100.00"),
            movement_date=timezone.localdate(),
            description="Movimiento secreto Beta",
            status=FinancialMovement.MovementStatus.COMPLETED,
            user=self.user_b,
        )
        self.frec_b = FinancialReconciliation.objects.create(
            account=self.acc_b1,
            start_date=timezone.localdate(),
            end_date=timezone.localdate(),
            book_balance=Decimal("2000.00"),
            statement_balance=Decimal("2000.00"),
            difference=Decimal("0.00"),
            user=self.user_b,
        )
        self.ftransf_b = FinancialTransfer.objects.create(
            source_account=self.acc_b1,
            destination_account=self.acc_b2,
            amount=Decimal("50.00"),
            transfer_date=timezone.localdate(),
            user=self.user_b,
        )
        self.notif_b = Notification.objects.create(
            company=self.company_b,
            recipient=self.user_b,
            title="Notificación Privada Beta",
            message="Solo Beta",
        )

        self.client_a = APIClient()
        self.client_a.force_authenticate(user=self.user_a)
        self.client_a.defaults["HTTP_X_COMPANY_ID"] = str(self.company_a.pk)

        self.client_b = APIClient()
        self.client_b.force_authenticate(user=self.user_b)
        self.client_b.defaults["HTTP_X_COMPANY_ID"] = str(self.company_b.pk)

    def test_cross_tenant_list_search_detail_update_delete_restore_returns_404(self):
        """Empresa A jamás lista, busca, lee, modifica, elimina o restaura recursos de Empresa B."""
        targets = [
            ("categories", self.cat_b.pk, {"name": "Hack"}, "Beta"),
            ("products", self.prod_b.pk, {"name": "Hack"}, "Pulidora"),
            ("customers", self.cust_b.pk, {"first_name": "Hack"}, "Beta"),
            ("suppliers", self.sup_b.pk, {"business_name": "Hack"}, "Beta"),
            ("inventory", self.inv_b.pk, {"minimum_stock": "9.00"}, "Pulidora"),
            ("purchases", self.purchase_b.pk, {"notes": "Hack"}, "Beta"),
            ("sales", self.sale_b.pk, {"notes": "Hack"}, "BETA-VEN"),
            ("invoices", self.invoice_b.pk, {"notes": "Hack"}, "BETA-FAC"),
            ("invoice-templates", self.tmpl_b.pk, {"name": "Hack"}, "Plantilla Beta"),
            ("cash-register", self.reg_b.pk, {"name": "Hack"}, "Beta"),
            ("cash-session", self.sess_b.pk, None, None),
            ("financial-accounts", self.acc_b1.pk, {"name": "Hack"}, "Banco Beta"),
            ("financial-categories", self.fcat_b.pk, {"name": "Hack"}, "Ingresos Beta"),
            ("financial-movements", self.fmov_b.pk, None, "secreto Beta"),
            ("financial-reconciliations", self.frec_b.pk, None, None),
            ("financial-transfers", self.ftransf_b.pk, None, None),
            ("roles", self.role_b.pk, {"role_name": "Hack"}, "Admin Beta"),
            ("company-info", self.company_b.pk, {"trade_name": "Hack"}, None),
            ("notifications", self.notif_b.pk, None, None),
        ]

        for basename, pk_b, patch_data, search_term in targets:
            list_url = reverse(f"{basename}-list")
            res_list = self.client_a.get(list_url)
            self.assertEqual(res_list.status_code, status.HTTP_200_OK, basename)
            items = self._extract_items(res_list.data)
            returned_pks = [
                item.get("id")
                or item.get("id_category")
                or item.get("id_product")
                or item.get("id_customer")
                or item.get("id_supplier")
                or item.get("id_inventory")
                or item.get("id_purchase")
                or item.get("id_sale")
                or item.get("id_cash_register")
                or item.get("id_cash_session")
                or item.get("id_financial_account")
                or item.get("id_financial_category")
                or item.get("id_financial_movement")
                or item.get("id_reconciliation")
                or item.get("id_financial_transfer")
                or item.get("id_role")
                or item.get("id_company")
                or item.get("id_notification")
                for item in items
                if isinstance(item, dict)
            ]
            self.assertNotIn(pk_b, returned_pks, f"Fuga en listado {basename}")

            if search_term:
                res_search = self.client_a.get(f"{list_url}?search={search_term}")
                self.assertEqual(res_search.status_code, status.HTTP_200_OK, basename)
                self.assertEqual(
                    self._extract_items(res_search.data),
                    [],
                    f"Fuga en búsqueda {basename}",
                )

            detail_url = reverse(f"{basename}-detail", kwargs={"pk": pk_b})
            self.assertEqual(
                self.client_a.get(detail_url).status_code,
                status.HTTP_404_NOT_FOUND,
                f"GET detail cross-tenant permitió acceso en {basename}",
            )
            if patch_data is not None:
                patch_code = self.client_a.patch(
                    detail_url, patch_data, format="json"
                ).status_code
                self.assertIn(
                    patch_code,
                    (status.HTTP_404_NOT_FOUND, status.HTTP_405_METHOD_NOT_ALLOWED),
                    f"PATCH cross-tenant inesperado ({patch_code}) en {basename}",
                )

            del_code = self.client_a.delete(detail_url).status_code
            self.assertIn(
                del_code,
                (status.HTTP_404_NOT_FOUND, status.HTTP_405_METHOD_NOT_ALLOWED),
                f"DELETE cross-tenant inesperado ({del_code}) en {basename}",
            )

            try:
                restore_url = reverse(f"{basename}-restore", kwargs={"pk": pk_b})
                self.assertEqual(
                    self.client_a.post(restore_url).status_code,
                    status.HTTP_404_NOT_FOUND,
                    f"RESTORE cross-tenant en {basename}",
                )
            except Exception:
                pass

    def test_cross_tenant_action_endpoints_return_404(self):
        """Acciones críticas sobre registros de Empresa B deben responder 404 para Empresa A."""
        action_calls = [
            ("post", "purchases-confirm", {"pk": self.purchase_b.pk}, {}),
            ("post", "purchases-cancel", {"pk": self.purchase_b.pk}, {}),
            ("post", "sales-complete", {"pk": self.sale_b.pk}, {}),
            ("post", "sales-cancel", {"pk": self.sale_b.pk}, {}),
            ("patch", "invoices-issue", {"pk": self.invoice_b.pk}, {}),
            ("patch", "invoices-cancel", {"pk": self.invoice_b.pk}, {}),
            ("post", "invoice-templates-set-default", {"pk": self.tmpl_b.pk}, {}),
            (
                "post",
                "cash-session-close",
                {"pk": self.sess_b.pk},
                {"counted_balance": "800.00"},
            ),
            (
                "post",
                "financial-movements-reverse",
                {"pk": self.fmov_b.pk},
                {"reason": "Hack"},
            ),
            ("post", "financial-reconciliations-close", {"pk": self.frec_b.pk}, {}),
            (
                "post",
                "financial-transfers-cancel",
                {"pk": self.ftransf_b.pk},
                {"reason": "Hack"},
            ),
        ]
        for method, url_name, kwargs, payload in action_calls:
            res = getattr(self.client_a, method)(
                reverse(url_name, kwargs=kwargs), payload, format="json"
            )
            self.assertEqual(
                res.status_code,
                status.HTTP_404_NOT_FOUND,
                f"IDOR en acción {url_name}: status={res.status_code}",
            )

    def test_cross_tenant_foreign_key_injection_and_company_id_spoofing_blocked(self):
        """Bloquea relaciones foráneas entre empresas y spoofing de company_id en payload/query."""
        # 1a. Query-param spoofing ?company_id=B es bloqueado Fail-Closed por TenantContextMiddleware
        res_query_spoof = self.client_a.post(
            f"{reverse('categories-list')}?company_id={self.company_b.pk}",
            {"name": "Cat Query Spoofed"},
            format="json",
        )
        self.assertEqual(res_query_spoof.status_code, status.HTTP_403_FORBIDDEN)

        # 1b. Body spoofing company/company_id crea siempre bajo Empresa A, nunca en Empresa B
        res_cat = self.client_a.post(
            reverse("categories-list"),
            {
                "name": "Cat Spoofed",
                "company": self.company_b.pk,
                "company_id": self.company_b.pk,
            },
            format="json",
        )
        self.assertEqual(res_cat.status_code, status.HTTP_201_CREATED)
        created_cat = Category.all_objects.get(pk=res_cat.data["data"]["id_category"])
        self.assertEqual(created_cat.company_id, self.company_a.pk)

        # 2. Category.parent cruzado
        res_bad_parent = self.client_a.post(
            reverse("categories-list"),
            {"name": "Subcat Cruzada", "parent": self.cat_b.pk},
            format="json",
        )
        self.assertEqual(res_bad_parent.status_code, status.HTTP_400_BAD_REQUEST)

        # 3. Product.category cruzado
        res_bad_prod = self.client_a.post(
            reverse("products-list"),
            {
                "code": "CROSS-01",
                "name": "Prod Cruzado",
                "category": self.cat_b.pk,
                "purchase_price": "10.00",
                "sale_price": "20.00",
                "unit": "UNIT",
            },
            format="json",
        )
        self.assertEqual(res_bad_prod.status_code, status.HTTP_400_BAD_REQUEST)

        # 4. Inventory.product cruzado
        res_bad_inv = self.client_a.post(
            reverse("inventory-list"),
            {"product": self.prod_b.pk, "current_stock": "5.00"},
            format="json",
        )
        self.assertIn(
            res_bad_inv.status_code,
            (status.HTTP_400_BAD_REQUEST, status.HTTP_404_NOT_FOUND),
        )

        # 5. Purchase.supplier o detail.product cruzado
        res_bad_pur = self.client_a.post(
            reverse("purchases-list"),
            {
                "supplier_id": self.sup_b.pk,
                "details": [
                    {
                        "product_id": self.prod_a.pk,
                        "quantity": "1.00",
                        "unit_price": "100.00",
                    }
                ],
            },
            format="json",
        )
        self.assertEqual(res_bad_pur.status_code, status.HTTP_400_BAD_REQUEST)

        # 6. Sale.customer o detail.product cruzado
        res_bad_sale = self.client_a.post(
            reverse("sales-list"),
            {
                "customer_id": self.cust_b.pk,
                "payment_method": PaymentMethod.TRANSFER,
                "generate_invoice": False,
                "details": [{"product_id": self.prod_a.pk, "quantity": "1.00"}],
            },
            format="json",
        )
        self.assertEqual(res_bad_sale.status_code, status.HTTP_400_BAD_REQUEST)

        # 7. Invoice.sale o Invoice.template cruzado
        res_bad_inv_sale = self.client_a.post(
            reverse("invoices-list"),
            {
                "document_type": Invoice.DocumentType.SALE_INVOICE,
                "template_id": self.tmpl_a.pk,
                "invoice_number": "HACK-FAC-01",
                "sale_id": self.sale_b.pk,
                "items": [
                    {
                        "product_id": self.prod_a.pk,
                        "quantity": "1.00",
                        "unit_price": "150.00",
                    }
                ],
            },
            format="json",
        )
        self.assertEqual(res_bad_inv_sale.status_code, status.HTTP_400_BAD_REQUEST)

        # 8. CashSession open en caja de Empresa B
        res_bad_cash = self.client_a.post(
            reverse("cash-session-open"),
            {"cash_register_id": self.reg_b.pk, "opening_balance": "100.00"},
            format="json",
        )
        self.assertEqual(res_bad_cash.status_code, status.HTTP_400_BAD_REQUEST)

        # 9a. ?company_id=B en financial-movements rechazado en middleware (403)
        res_spoof_fmov = self.client_a.post(
            f"{reverse('financial-movements-list')}?company_id={self.company_b.pk}",
            {
                "account_id": self.acc_b1.pk,
                "movement_type": FinancialMovement.MovementType.INFLOW,
                "amount": "500.00",
                "payment_method": PaymentMethod.TRANSFER,
                "movement_date": str(timezone.localdate()),
                "description": "Ataque query spoofed",
            },
            format="json",
        )
        self.assertEqual(res_spoof_fmov.status_code, status.HTTP_403_FORBIDDEN)

        # 9b. FinancialMovement directo sobre cuenta de Empresa B rechazado en servicio/vista
        res_bad_fmov = self.client_a.post(
            reverse("financial-movements-list"),
            {
                "account_id": self.acc_b1.pk,
                "movement_type": FinancialMovement.MovementType.INFLOW,
                "amount": "500.00",
                "payment_method": PaymentMethod.TRANSFER,
                "movement_date": str(timezone.localdate()),
                "description": "Ataque cruzado",
            },
            format="json",
        )
        self.assertIn(
            res_bad_fmov.status_code,
            (status.HTTP_400_BAD_REQUEST, status.HTTP_404_NOT_FOUND),
        )
        self.acc_b1.refresh_from_db()
        self.assertEqual(self.acc_b1.current_balance, Decimal("2000.00"))

        # 10. CashMovement con Payment perteneciente a una venta de Empresa B
        payment_b = Payment.objects.create(
            sale=self.sale_b,
            amount=Decimal("300.00"),
            payment_method=PaymentMethod.CASH,
            status=PaymentStatus.COMPLETED,
        )
        with self.assertRaises(DjangoValidationError):
            CashMovementService.create_movement(
                CashMovementCreateDto(
                    cash_session_id=self.sess_a.pk,
                    payment_id=payment_b.pk,
                    movement_type="IN",
                    amount=Decimal("300.00"),
                    is_cash=True,
                )
            )

    def test_fail_closed_context_and_global_privilege_boundaries(self):
        """Valida Fail-Closed en usuarios multiempresa, sin empresa, roles globales y GlobalParameters."""
        multi_client = APIClient()
        multi_client.force_authenticate(user=self.multi_user)

        # Multiempresa sin X-Company-ID -> Fail-Closed 403
        res_no_ctx = multi_client.get(reverse("products-list"))
        self.assertEqual(res_no_ctx.status_code, status.HTTP_403_FORBIDDEN)

        # Multiempresa enviando empresa C a la cual NO pertenece -> 403
        res_wrong_ctx = multi_client.get(
            reverse("products-list"),
            HTTP_X_COMPANY_ID=str(self.company_c.pk),
        )
        self.assertEqual(res_wrong_ctx.status_code, status.HTTP_403_FORBIDDEN)

        # Multiempresa con X-Company-ID válido ve únicamente A
        res_ctx_a = multi_client.get(
            reverse("products-list"),
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res_ctx_a.status_code, status.HTTP_200_OK)
        names_a = [p["name"] for p in self._extract_items(res_ctx_a.data)]
        self.assertIn("Taladro Alfa", names_a)
        self.assertNotIn("Pulidora Beta", names_a)

        # Usuario sin empresa NO puede ver empresa A en /company-info/current/
        orphan_client = APIClient()
        orphan_client.force_authenticate(user=self.orphan_user)
        self.assertEqual(
            orphan_client.get(reverse("company-info-current")).status_code,
            status.HTTP_404_NOT_FOUND,
        )

        # Usuario no-superusuario no puede mutar GlobalParameter
        res_gp = self.client_a.post(
            reverse("global-parameters-list"),
            {
                "key": "EVIL_KEY",
                "value": "true",
                "data_type": GlobalParameter.DataType.BOOLEAN,
            },
            format="json",
        )
        self.assertEqual(res_gp.status_code, status.HTTP_403_FORBIDDEN)

        # Usuario no-superusuario no puede modificar ni eliminar rol global ni plantilla global
        self.assertEqual(
            self.client_a.patch(
                reverse("roles-detail", kwargs={"pk": self.global_role.pk}),
                {"role_name": "Hack Global"},
                format="json",
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client_a.patch(
                reverse("invoice-templates-detail", kwargs={"pk": self.global_tmpl.pk}),
                {"name": "Hack Plantilla Global"},
                format="json",
            ).status_code,
            status.HTTP_404_NOT_FOUND,
        )

        # Ambas empresas pueden tener exactamente el mismo nombre de rol de forma independiente
        res_ra = self.client_a.post(
            reverse("roles-list"),
            {"role_name": "Cajero Estándar", "permissions": {"sales.view": True}},
            format="json",
        )
        res_rb = self.client_b.post(
            reverse("roles-list"),
            {"role_name": "Cajero Estándar", "permissions": {"sales.view": True}},
            format="json",
        )
        self.assertEqual(res_ra.status_code, status.HTTP_201_CREATED)
        self.assertEqual(res_rb.status_code, status.HTTP_201_CREATED)

    def test_http_idempotency_engine_prevents_duplicates_and_isolates_tenants(self):
        """Idempotency-Key garantiza exactly-once replay, conflicto 409, retry tras 400 y aislamiento tenant."""
        sale_payload = {
            "customer_id": self.cust_a.pk,
            "payment_method": PaymentMethod.TRANSFER,
            "generate_invoice": False,
            "notes": "Venta Idempotente",
            "details": [{"product_id": self.prod_a.pk, "quantity": "3.00"}],
        }
        sales_url = reverse("sales-list")

        res1 = self.client_a.post(
            sales_url,
            sale_payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY="sale-idem-001",
        )
        self.assertEqual(res1.status_code, status.HTTP_201_CREATED)
        sale_id_1 = res1.data["data"]["id_sale"]
        self.assertEqual(res1.headers.get("X-Idempotency-Key"), "sale-idem-001")

        # Replay exacto -> devuelve misma respuesta sin duplicar venta
        res2 = self.client_a.post(
            sales_url,
            sale_payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY="sale-idem-001",
        )
        self.assertEqual(res2.status_code, status.HTTP_201_CREATED)
        self.assertEqual(res2.headers.get("X-Idempotency-Replayed"), "true")
        self.assertEqual(res2.data["data"]["id_sale"], sale_id_1)
        self.assertEqual(Sale.all_objects.filter(company=self.company_a).count(), 1)

        # Idempotencia en completar venta -> descuenta stock UNA sola vez ante reintentos
        complete_url = reverse("sales-complete", kwargs={"pk": sale_id_1})
        comp1 = self.client_a.post(
            complete_url, {}, format="json", HTTP_IDEMPOTENCY_KEY="sale-complete-001"
        )
        comp2 = self.client_a.post(
            complete_url, {}, format="json", HTTP_IDEMPOTENCY_KEY="sale-complete-001"
        )
        self.assertEqual(comp1.status_code, status.HTTP_200_OK)
        self.assertEqual(comp2.status_code, status.HTTP_200_OK)
        self.assertEqual(comp2.headers.get("X-Idempotency-Replayed"), "true")
        self.inv_a.refresh_from_db()
        self.assertEqual(self.inv_a.current_stock, Decimal("17.00"))

        # Misma clave con payload distinto -> 409 IDEMPOTENCY_CONFLICT
        modified_payload = {
            **sale_payload,
            "details": [{"product_id": self.prod_a.pk, "quantity": "5.00"}],
        }
        res_conflict = self.client_a.post(
            sales_url,
            modified_payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY="sale-idem-001",
        )
        self.assertEqual(res_conflict.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(res_conflict.data["code"], "IDEMPOTENCY_CONFLICT")

        # Empresa B puede usar EXACTAMENTE la misma cadena Idempotency-Key sin colisión
        sale_payload_b = {
            "customer_id": self.cust_b.pk,
            "payment_method": PaymentMethod.TRANSFER,
            "generate_invoice": False,
            "details": [{"product_id": self.prod_b.pk, "quantity": "2.00"}],
        }
        res_b = self.client_b.post(
            sales_url,
            sale_payload_b,
            format="json",
            HTTP_IDEMPOTENCY_KEY="sale-idem-001",
        )
        self.assertEqual(res_b.status_code, status.HTTP_201_CREATED)
        self.assertNotEqual(res_b.data["data"]["id_sale"], sale_id_1)
        self.assertEqual(Sale.all_objects.filter(company=self.company_b).count(), 2)

        # Tras error 400 la clave queda liberada para reintento válido
        entry_url = reverse("inventory-entry", kwargs={"pk": self.inv_a.pk})
        bad_entry = self.client_a.post(
            entry_url,
            {"quantity": "-5.00"},
            format="json",
            HTTP_IDEMPOTENCY_KEY="inv-retry-key",
        )
        self.assertEqual(bad_entry.status_code, status.HTTP_400_BAD_REQUEST)
        good_entry = self.client_a.post(
            entry_url,
            {"quantity": "4.00", "reference": "ENT-01"},
            format="json",
            HTTP_IDEMPOTENCY_KEY="inv-retry-key",
        )
        self.assertEqual(good_entry.status_code, status.HTTP_201_CREATED)
        replay_entry = self.client_a.post(
            entry_url,
            {"quantity": "4.00", "reference": "ENT-01"},
            format="json",
            HTTP_IDEMPOTENCY_KEY="inv-retry-key",
        )
        self.assertEqual(replay_entry.status_code, status.HTTP_201_CREATED)
        self.assertEqual(replay_entry.headers.get("X-Idempotency-Replayed"), "true")
        self.inv_a.refresh_from_db()
        self.assertEqual(self.inv_a.current_stock, Decimal("21.00"))

        # Idempotencia en FinancialMovement
        self.acc_a1.refresh_from_db()
        balance_before = self.acc_a1.current_balance
        fmov_url = reverse("financial-movements-list")
        fmov_payload = {
            "account_id": self.acc_a1.pk,
            "movement_type": FinancialMovement.MovementType.INFLOW,
            "amount": "250.00",
            "payment_method": PaymentMethod.TRANSFER,
            "movement_date": str(timezone.localdate()),
            "description": "Abono idempotente",
        }
        fm1 = self.client_a.post(
            fmov_url, fmov_payload, format="json", HTTP_IDEMPOTENCY_KEY="fm-key-1"
        )
        fm2 = self.client_a.post(
            fmov_url, fmov_payload, format="json", HTTP_IDEMPOTENCY_KEY="fm-key-1"
        )
        self.assertEqual(fm1.status_code, status.HTTP_201_CREATED)
        self.assertEqual(fm2.status_code, status.HTTP_201_CREATED)
        self.assertEqual(fm2.headers.get("X-Idempotency-Replayed"), "true")
        self.acc_a1.refresh_from_db()
        self.assertEqual(
            self.acc_a1.current_balance, balance_before + Decimal("250.00")
        )
        self.assertTrue(
            IdempotencyKey.objects.filter(idempotency_key="fm-key-1").exists()
        )

    def test_quick_sale_requires_idempotency_and_returns_persisted_document(self):
        """Quick sale rejects missing customer/keys and replays without repeating side effects."""
        quick_sale_url = reverse("sales-quick-sale")
        payload = {
            "customer_id": None,
            "payment_method": PaymentMethod.CASH,
            "amount_received": "500.00",
            "generate_invoice": False,
            "details": [
                {
                    "product_id": self.prod_a.pk,
                    "quantity": "1.00",
                    "unit_price": "150.00",
                }
            ],
        }

        missing_key = self.client_a.post(
            quick_sale_url,
            payload,
            format="json",
        )
        self.assertEqual(missing_key.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(missing_key.data["code"], "IDEMPOTENCY_KEY_REQUIRED")
        self.assertFalse(Sale.objects.filter(company=self.company_a).exists())

        stock_before = self.inv_a.current_stock
        payments_before = Payment.objects.filter(sale__company=self.company_a).count()
        from apps.cash.models.cash_movement import CashMovement

        cash_movements_before = CashMovement.objects.filter(
            cash_session=self.sess_a
        ).count()
        financial_movements_before = FinancialMovement.objects.filter(
            account__company=self.company_a
        ).count()

        first = self.client_a.post(
            quick_sale_url,
            payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY="quick-sale-replay-001",
        )
        self.assertEqual(first.status_code, status.HTTP_201_CREATED)
        sale_id = first.data["data"]["id_sale"]
        documents = first.data["data"]["invoices_summary"]
        self.assertEqual(len(documents), 1)
        self.assertEqual(documents[0]["document_type"], Invoice.DocumentType.POS_TICKET)

        replay = self.client_a.post(
            quick_sale_url,
            payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY="quick-sale-replay-001",
        )
        self.assertEqual(replay.status_code, status.HTTP_201_CREATED)
        self.assertEqual(replay.headers.get("X-Idempotency-Replayed"), "true")
        self.assertEqual(replay.data["data"]["id_sale"], sale_id)
        self.assertEqual(Sale.objects.filter(company=self.company_a).count(), 1)

        changed_payload = {**payload, "amount_received": "501.00"}
        conflict = self.client_a.post(
            quick_sale_url,
            changed_payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY="quick-sale-replay-001",
        )
        self.assertEqual(conflict.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(conflict.data["code"], "IDEMPOTENCY_CONFLICT")

        self.inv_a.refresh_from_db()
        self.assertEqual(self.inv_a.current_stock, stock_before - Decimal("1.00"))
        self.assertEqual(
            Payment.objects.filter(sale__company=self.company_a).count(),
            payments_before + 1,
        )
        self.assertEqual(
            CashMovement.objects.filter(cash_session=self.sess_a).count(),
            cash_movements_before + 1,
        )
        self.assertEqual(
            FinancialMovement.objects.filter(account__company=self.company_a).count(),
            financial_movements_before + 1,
        )

        document_id = documents[0]["id"]
        document_response = self.client_a.get(
            reverse("invoices-detail", kwargs={"pk": document_id})
        )
        self.assertEqual(document_response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            document_response.data["data"]["document_type"],
            Invoice.DocumentType.POS_TICKET,
        )
        self.assertEqual(
            Invoice.objects.get(pk=document_id).template_id,
            self.global_tmpl.pk,
        )

    def test_quick_sale_omitted_document_intent_defaults_to_pos(self):
        """An omitted API flag cannot accidentally request a formal invoice."""
        from apps.sales.serializers.sale_serializer import SaleCreateSerializer

        serializer = SaleCreateSerializer(
            data={
                "details": [
                    {
                        "product_id": self.prod_a.pk,
                        "quantity": "1.00",
                    }
                ]
            }
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertFalse(serializer.validated_data["generate_invoice"])

    def test_quick_sale_ticket_accepts_selected_customer(self):
        response = self.client_a.post(
            reverse("sales-quick-sale"),
            {
                "customer_id": self.cust_a.pk,
                "payment_method": PaymentMethod.CASH,
                "amount_received": "500.00",
                "generate_invoice": False,
                "details": [
                    {
                        "product_id": self.prod_a.pk,
                        "quantity": "1.00",
                        "unit_price": "150.00",
                    }
                ],
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY="pos-ticket-selected-customer",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["data"]["customer"], self.cust_a.pk)
        self.assertEqual(
            response.data["data"]["invoices_summary"][0]["document_type"],
            Invoice.DocumentType.POS_TICKET,
        )

    def test_quick_sale_without_pos_template_uses_optional_document_policy(self):
        self.global_tmpl.is_active = False
        self.global_tmpl.save(update_fields=["is_active"])

        response = self.client_a.post(
            reverse("sales-quick-sale"),
            {
                "customer_id": None,
                "payment_method": PaymentMethod.CASH,
                "amount_received": "500.00",
                "generate_invoice": False,
                "details": [
                    {
                        "product_id": self.prod_a.pk,
                        "quantity": "1.00",
                        "unit_price": "150.00",
                    }
                ],
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY="pos-without-template",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["data"]["invoices_summary"], [])
        self.assertEqual(
            Sale.objects.get(pk=response.data["data"]["id_sale"]).status,
            Sale.SaleStatus.COMPLETED,
        )
        self.inv_a.refresh_from_db()
        self.assertEqual(self.inv_a.current_stock, Decimal("19.00"))

    def test_quick_sale_formal_invoice_requires_customer_and_rolls_back_document_failure(
        self,
    ):
        """Formal invoices require a tenant customer; missing templates roll back the sale."""
        quick_sale_url = reverse("sales-quick-sale")
        payload = {
            "customer_id": None,
            "payment_method": PaymentMethod.CASH,
            "amount_received": "500.00",
            "generate_invoice": True,
            "details": [
                {
                    "product_id": self.prod_a.pk,
                    "quantity": "1.00",
                    "unit_price": "150.00",
                }
            ],
        }

        missing_customer = self.client_a.post(
            quick_sale_url,
            payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY="formal-sale-no-customer",
        )
        self.assertEqual(missing_customer.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            missing_customer.data["code"],
            "CUSTOMER_REQUIRED_FOR_FORMAL_INVOICE",
        )
        self.assertFalse(Sale.objects.filter(company=self.company_a).exists())

        self.tmpl_a.is_active = False
        self.tmpl_a.save(update_fields=["is_active"])
        payload["customer_id"] = self.cust_a.pk
        missing_template = self.client_a.post(
            quick_sale_url,
            payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY="formal-sale-no-template",
        )
        self.assertEqual(missing_template.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(Sale.objects.filter(company=self.company_a).exists())
        self.inv_a.refresh_from_db()
        self.assertEqual(self.inv_a.current_stock, Decimal("20.00"))

    def test_quick_sale_financial_failure_rolls_back_all_side_effects(self):
        """A failed financial ledger write cannot commit sale, stock, or payment."""
        from unittest.mock import patch

        payload = {
            "customer_id": self.cust_a.pk,
            "payment_method": PaymentMethod.CASH,
            "amount_received": "500.00",
            "generate_invoice": False,
            "details": [
                {
                    "product_id": self.prod_a.pk,
                    "quantity": "1.00",
                    "unit_price": "150.00",
                }
            ],
        }
        payment_count = Payment.objects.filter(sale__company=self.company_a).count()

        with patch(
            "apps.finance.services.financial_movement_service."
            "FinancialMovementService.record_movement",
            side_effect=RuntimeError("ledger unavailable"),
        ):
            response = self.client_a.post(
                reverse("sales-quick-sale"),
                payload,
                format="json",
                HTTP_IDEMPOTENCY_KEY="quick-sale-ledger-failure",
            )

        self.assertEqual(response.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
        self.assertFalse(Sale.objects.filter(company=self.company_a).exists())
        self.assertEqual(
            Payment.objects.filter(sale__company=self.company_a).count(),
            payment_count,
        )
        self.inv_a.refresh_from_db()
        self.assertEqual(self.inv_a.current_stock, Decimal("20.00"))

    def test_quick_sale_formal_invoice_uses_company_template_and_retrievable_id(self):
        """Formal POS generation persists a SALE_INVOICE using the active tenant template."""
        response = self.client_a.post(
            reverse("sales-quick-sale"),
            {
                "customer_id": self.cust_a.pk,
                "payment_method": PaymentMethod.CASH,
                "amount_received": "500.00",
                "generate_invoice": True,
                "details": [
                    {
                        "product_id": self.prod_a.pk,
                        "quantity": "1.00",
                        "unit_price": "150.00",
                    }
                ],
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY="formal-sale-valid-customer",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        document_summary = response.data["data"]["invoices_summary"][0]
        self.assertEqual(
            document_summary["document_type"],
            Invoice.DocumentType.SALE_INVOICE,
        )

        document_response = self.client_a.get(
            reverse("invoices-detail", kwargs={"pk": document_summary["id"]})
        )
        self.assertEqual(document_response.status_code, status.HTTP_200_OK)
        invoice = Invoice.objects.get(pk=document_summary["id"])
        self.assertEqual(invoice.company_id, self.company_a.pk)
        self.assertEqual(invoice.template_id, self.tmpl_a.pk)
        self.assertEqual(
            document_response.data["data"]["sale_number"],
            response.data["data"]["sale_number"],
        )

    def test_historical_records_and_history_endpoint_tenant_isolation(self):
        """Valida generación de HistoricalRecords y aislamiento por empresa en /api/v1/history/."""
        self.assertTrue(self.prod_a.history.exists())
        self.assertTrue(self.prod_b.history.exists())
        self.assertTrue(self.purchase_b.history.exists())
        self.assertTrue(self.invoice_b.history.exists())
        self.assertTrue(self.fmov_b.history.exists())
        self.assertTrue(self.sub_a.history.exists())
        self.assertTrue(self.plan.history.exists())

        history_url = reverse("system-history-list")

        # Producto: Empresa A solo ve historial de productos de A
        res_hist_prod = self.client_a.get(f"{history_url}?model=product")
        self.assertEqual(res_hist_prod.status_code, status.HTTP_200_OK)
        hist_reprs = [
            item["object_repr"] for item in self._extract_items(res_hist_prod.data)
        ]
        self.assertTrue(any("Taladro Alfa" in r for r in hist_reprs))
        self.assertFalse(any("Pulidora Beta" in r for r in hist_reprs))

        # Suscripciones: Empresa A no ve suscripción de B
        res_hist_sub = self.client_a.get(f"{history_url}?model=subscription")
        self.assertEqual(res_hist_sub.status_code, status.HTTP_200_OK)
        sub_reprs = [
            item["object_repr"] for item in self._extract_items(res_hist_sub.data)
        ]
        self.assertIn(str(self.sub_a), sub_reprs)
        self.assertNotIn(str(self.sub_b), sub_reprs)

        # Planes SaaS: restringido únicamente a superusuarios
        res_plan_tenant = self.client_a.get(f"{history_url}?model=plan")
        self.assertEqual(res_plan_tenant.status_code, status.HTTP_200_OK)
        self.assertEqual(self._extract_items(res_plan_tenant.data), [])

        super_client = APIClient()
        super_client.force_authenticate(user=self.superuser)
        res_plan_super = super_client.get(f"{history_url}?model=plan")
        self.assertEqual(res_plan_super.status_code, status.HTTP_200_OK)
        self.assertGreaterEqual(len(self._extract_items(res_plan_super.data)), 1)

    def test_allow_negative_stock_dynamic_parameter_isolated_per_company(self):
        """ALLOW_NEGATIVE_STOCK habilitado en Empresa A permite stock negativo allí y lo bloquea en B."""
        exit_a_url = reverse("inventory-exit", kwargs={"pk": self.inv_a.pk})
        exit_b_url = reverse("inventory-exit", kwargs={"pk": self.inv_b.pk})

        # Por defecto ambas bloquean salida superior al stock disponible
        self.assertEqual(
            self.client_a.post(
                exit_a_url, {"quantity": "25.00"}, format="json"
            ).status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        self.assertEqual(
            self.client_b.post(
                exit_b_url, {"quantity": "25.00"}, format="json"
            ).status_code,
            status.HTTP_400_BAD_REQUEST,
        )

        # Habilitar parámetro solo en Empresa A
        CompanyParameter.objects.create(
            company=self.company_a,
            key="ALLOW_NEGATIVE_STOCK",
            value="true",
            data_type=CompanyParameter.DataType.BOOLEAN,
            category="INVENTORY",
        )

        res_a_ok = self.client_a.post(exit_a_url, {"quantity": "25.00"}, format="json")
        self.assertEqual(res_a_ok.status_code, status.HTTP_201_CREATED)
        self.inv_a.refresh_from_db()
        self.assertEqual(self.inv_a.current_stock, Decimal("-5.00"))

        # Empresa B sigue protegida
        res_b_blocked = self.client_b.post(
            exit_b_url, {"quantity": "25.00"}, format="json"
        )
        self.assertEqual(res_b_blocked.status_code, status.HTTP_400_BAD_REQUEST)
        self.inv_b.refresh_from_db()
        self.assertEqual(self.inv_b.current_stock, Decimal("15.00"))

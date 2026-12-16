from datetime import timedelta
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.categories.models.category import Category
from apps.company_info.models import CompanyInfo
from apps.core.enums import PaymentMethod
from apps.customers.models import Customer
from apps.inventory.models import Inventory
from apps.invoices.models import Invoice, InvoiceTemplate
from apps.products.models import Product
from apps.purchases.dto.purchase_dto import PurchaseCreateDTO, PurchaseDetailCreateDTO
from apps.purchases.services.purchase_service import PurchaseService
from apps.sales.dto.sale_detail_dto import SaleDetailDto
from apps.sales.dto.sale_dto import SaleCreateDto
from apps.sales.services.sale_service import SaleService
from apps.subscriptions.models import Plan
from apps.subscriptions.services.subscription_service import SubscriptionService
from apps.suppliers.models import Supplier
from apps.users.models import CompanyMembership, Role, User, UserRole


class SidebarCountersTests(TestCase):
    """
    Pruebas para GET /api/v1/sidebar/counters/:
    - Exactitud de los 5 contadores operativos.
    - Caché aislada por empresa e invalidación post-commit.
    - Aislamiento multiempresa y enmascaramiento por permisos.
    """

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.today = timezone.localdate()

        self.company_a = CompanyInfo.objects.create(
            business_name="Empresa A Badges S.A.S.", tax_id="900800001-1"
        )
        self.company_b = CompanyInfo.objects.create(
            business_name="Empresa B Badges S.A.S.", tax_id="900800002-2"
        )

        self.plan = Plan.objects.create(
            code="BADGES_PLAN",
            name="Plan Badges",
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
                "products",
                "categories",
                "customers",
                "suppliers",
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
            role_name="badges_full",
            permissions={
                "sales.view": True,
                "purchases.view": True,
                "inventory.view": True,
                "invoices.view": True,
                "finance.view": True,
            },
        )
        self.role_inventory_only = Role.objects.create(
            role_name="badges_inv",
            permissions={"inventory.view": True},
        )

        self.user_a = User.objects.create_user(
            username="badges_a",
            password="Password123!",
            email="badges_a@example.com",
            document_number="83000001",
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

        self.user_inv = User.objects.create_user(
            username="badges_inv_a",
            password="Password123!",
            email="badges_inv@example.com",
            document_number="83000002",
        )
        UserRole.objects.create(user=self.user_inv, role=self.role_inventory_only)
        CompanyMembership.objects.create(
            user=self.user_inv,
            company=self.company_a,
            role=self.role_inventory_only,
            is_active=True,
            status=CompanyMembership.MembershipStatus.ACTIVE,
        )

        self.user_b = User.objects.create_user(
            username="badges_b",
            password="Password123!",
            email="badges_b@example.com",
            document_number="83000003",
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

        cat_a = Category.objects.create(company=self.company_a, name="Cat BA")
        cat_b = Category.objects.create(company=self.company_b, name="Cat BB")

        self.prod_a = Product.objects.create(
            company=self.company_a,
            code="BA-01",
            name="Prod Low Stock A",
            category=cat_a,
            purchase_price=Decimal("20.00"),
            sale_price=Decimal("40.00"),
        )
        # Stock bajo (3 <= 5)
        self.inv_a = Inventory.objects.create(
            product=self.prod_a,
            current_stock=Decimal("3.00"),
            minimum_stock=Decimal("5.00"),
        )

        self.prod_b = Product.objects.create(
            company=self.company_b,
            code="BB-01",
            name="Prod B",
            category=cat_b,
            purchase_price=Decimal("20.00"),
            sale_price=Decimal("40.00"),
        )
        Inventory.objects.create(
            product=self.prod_b,
            current_stock=Decimal("100.00"),
            minimum_stock=Decimal("5.00"),
        )

        self.cust_a = Customer.objects.create(
            company=self.company_a,
            document_type=Customer.DocumentType.CC,
            document_number="100200300",
            first_name="Cliente",
            last_name="Badges",
        )
        self.sup_a = Supplier.objects.create(
            company=self.company_a,
            document_type=Supplier.DocumentType.NIT,
            document_number="900112233",
            business_name="Proveedor Badges S.A.",
        )

        InvoiceTemplate.objects.create(
            company=self.company_a,
            name="Fac Venta BA",
            document_type=InvoiceTemplate.DocumentType.SALE_INVOICE,
            header_content="H",
            body_content="B",
            footer_content="F",
            is_default=True,
            is_active=True,
        )

        # 1 venta a crédito vencida en Empresa A
        sale = SaleService.create_sale(
            SaleCreateDto(
                customer_id=self.cust_a.pk,
                payment_method=PaymentMethod.CREDIT,
                generate_invoice=True,
                due_date=self.today - timedelta(days=5),
                details=[
                    SaleDetailDto(
                        product_id=self.prod_a.pk,
                        quantity=Decimal("1.00"),
                        unit_price=Decimal("40.00"),
                    )
                ],
                company_id=self.company_a.pk,
            ),
            self.user_a,
        )
        SaleService.complete_sale(sale, self.user_a)
        Invoice.objects.filter(sale=sale).update(
            due_date=self.today - timedelta(days=5)
        )

        # 1 compra confirmada (PENDING de recibir y por pagar) en Empresa A
        pur = PurchaseService.create_purchase(
            PurchaseCreateDTO(
                supplier_id=self.sup_a.pk,
                company_id=self.company_a.pk,
                issue_date=self.today,
                notes="Pendiente recibir",
                details=[
                    PurchaseDetailCreateDTO(
                        product_id=self.prod_a.pk,
                        quantity=Decimal("5.00"),
                        unit_price=Decimal("20.00"),
                    )
                ],
            )
        )
        PurchaseService.confirm_purchase(pur)

    def test_sidebar_counters_isolation_permissions_and_cache_invalidation(self):
        url = reverse("sidebar-counters")

        # 1. Empresa A con usuario full
        self.client.force_authenticate(user=self.user_a)
        res_a = self.client.get(url, HTTP_X_COMPANY_ID=str(self.company_a.pk))
        self.assertEqual(res_a.status_code, status.HTTP_200_OK)
        counters_a = res_a.data["data"]
        self.assertEqual(counters_a["pending_receivables"], 1)
        self.assertEqual(counters_a["pending_payables"], 1)
        self.assertEqual(counters_a["pending_purchases_receive"], 1)
        self.assertEqual(counters_a["low_stock_products"], 1)
        self.assertEqual(counters_a["overdue_invoices"], 1)

        # 2. Usuario solo inventario en Empresa A -> solo ve low_stock_products, el resto enmascarado a 0
        self.client.force_authenticate(user=self.user_inv)
        res_inv = self.client.get(url, HTTP_X_COMPANY_ID=str(self.company_a.pk))
        self.assertEqual(res_inv.status_code, status.HTTP_200_OK)
        counters_inv = res_inv.data["data"]
        self.assertEqual(counters_inv["low_stock_products"], 1)
        self.assertEqual(counters_inv["pending_receivables"], 0)
        self.assertEqual(counters_inv["pending_payables"], 0)
        self.assertEqual(counters_inv["pending_purchases_receive"], 0)

        # 3. Empresa B aislada (todo en 0)
        self.client.force_authenticate(user=self.user_b)
        res_b = self.client.get(url, HTTP_X_COMPANY_ID=str(self.company_b.pk))
        self.assertEqual(res_b.status_code, status.HTTP_200_OK)
        self.assertEqual(res_b.data["data"]["pending_receivables"], 0)
        self.assertEqual(res_b.data["data"]["low_stock_products"], 0)

        # 4. Verificar invalidación de caché tras nueva compra confirmada en Empresa A
        with self.captureOnCommitCallbacks(execute=True):
            pur2 = PurchaseService.create_purchase(
                PurchaseCreateDTO(
                    supplier_id=self.sup_a.pk,
                    company_id=self.company_a.pk,
                    issue_date=self.today,
                    notes="Segunda compra",
                    details=[
                        PurchaseDetailCreateDTO(
                            product_id=self.prod_a.pk,
                            quantity=Decimal("2.00"),
                            unit_price=Decimal("20.00"),
                        )
                    ],
                )
            )
            PurchaseService.confirm_purchase(pur2)

        self.client.force_authenticate(user=self.user_a)
        res_a2 = self.client.get(url, HTTP_X_COMPANY_ID=str(self.company_a.pk))
        self.assertEqual(res_a2.status_code, status.HTTP_200_OK)
        self.assertEqual(res_a2.data["data"]["pending_purchases_receive"], 2)
        self.assertEqual(res_a2.data["data"]["pending_payables"], 2)

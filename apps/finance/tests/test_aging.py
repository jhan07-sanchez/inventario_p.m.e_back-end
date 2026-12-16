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


class AgingReportTests(TestCase):
    """
    Pruebas para Aging (envejecimiento financiero) de Cartera (CxC) y Cuentas por Pagar (CxP).
    """

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.today = timezone.localdate()

        self.company_a = CompanyInfo.objects.create(
            business_name="Empresa A Aging S.A.S.", tax_id="900600001-1"
        )
        self.company_b = CompanyInfo.objects.create(
            business_name="Empresa B Aging S.A.S.", tax_id="900600002-2"
        )

        self.plan = Plan.objects.create(
            code="AGING_PLAN",
            name="Plan Aging",
            price=Decimal("0.00"),
            billing_cycle=Plan.BillingCycle.MONTHLY,
            max_users=10,
            max_products=1000,
            max_invoices_per_month=1000,
            enabled_modules=[
                "sales",
                "purchases",
                "finance",
                "invoices",
                "products",
                "categories",
                "customers",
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

        self.role = Role.objects.create(
            role_name="aging_full",
            permissions={
                "sales.view": True,
                "sales.create": True,
                "sales.complete": True,
                "purchases.view": True,
                "purchases.create": True,
                "purchases.update": True,
                "finance.view": True,
            },
        )

        self.user_a = User.objects.create_user(
            username="aging_a",
            password="Password123!",
            email="aging_a@example.com",
            document_number="81000001",
        )
        UserRole.objects.create(user=self.user_a, role=self.role)
        CompanyMembership.objects.create(
            user=self.user_a,
            company=self.company_a,
            role=self.role,
            is_owner=True,
            is_active=True,
            status=CompanyMembership.MembershipStatus.ACTIVE,
        )

        self.user_b = User.objects.create_user(
            username="aging_b",
            password="Password123!",
            email="aging_b@example.com",
            document_number="81000002",
        )
        UserRole.objects.create(user=self.user_b, role=self.role)
        CompanyMembership.objects.create(
            user=self.user_b,
            company=self.company_b,
            role=self.role,
            is_owner=True,
            is_active=True,
            status=CompanyMembership.MembershipStatus.ACTIVE,
        )

        cat_a = Category.objects.create(company=self.company_a, name="Cat A")
        cat_b = Category.objects.create(company=self.company_b, name="Cat B")

        self.prod_a = Product.objects.create(
            company=self.company_a,
            code="AG-A",
            name="Producto Aging A",
            category=cat_a,
            purchase_price=Decimal("50.00"),
            sale_price=Decimal("100.00"),
        )
        Inventory.objects.create(product=self.prod_a, current_stock=Decimal("500.00"))

        self.prod_b = Product.objects.create(
            company=self.company_b,
            code="AG-B",
            name="Producto Aging B",
            category=cat_b,
            purchase_price=Decimal("50.00"),
            sale_price=Decimal("100.00"),
        )
        Inventory.objects.create(product=self.prod_b, current_stock=Decimal("500.00"))

        self.cust_a = Customer.objects.create(
            company=self.company_a,
            document_type=Customer.DocumentType.NIT,
            document_number="901000111",
            business_name="Cliente Cartera A",
        )
        self.cust_b = Customer.objects.create(
            company=self.company_b,
            document_type=Customer.DocumentType.NIT,
            document_number="901000222",
            business_name="Cliente Cartera B",
        )

        self.sup_a = Supplier.objects.create(
            company=self.company_a,
            document_type=Supplier.DocumentType.NIT,
            document_number="902000111",
            business_name="Proveedor CxP A",
        )
        self.sup_b = Supplier.objects.create(
            company=self.company_b,
            document_type=Supplier.DocumentType.NIT,
            document_number="902000222",
            business_name="Proveedor CxP B",
        )

        InvoiceTemplate.objects.create(
            company=self.company_a,
            name="Fac Venta A",
            document_type=InvoiceTemplate.DocumentType.SALE_INVOICE,
            header_content="H",
            body_content="B",
            footer_content="F",
            is_default=True,
            is_active=True,
        )
        InvoiceTemplate.objects.create(
            company=self.company_a,
            name="Fac Compra A",
            document_type=InvoiceTemplate.DocumentType.PURCHASE_INVOICE,
            header_content="H",
            body_content="B",
            footer_content="F",
            is_default=True,
            is_active=True,
        )
        InvoiceTemplate.objects.create(
            company=self.company_b,
            name="Fac Venta B",
            document_type=InvoiceTemplate.DocumentType.SALE_INVOICE,
            header_content="H",
            body_content="B",
            footer_content="F",
            is_default=True,
            is_active=True,
        )

        # Crear 4 ventas a crédito en Empresa A en cada bucket (15d, 45d, 75d, 120d vencidas)
        for qty, days_ago in ((1, 15), (2, 45), (3, 75), (4, 120)):
            sale = SaleService.create_sale(
                SaleCreateDto(
                    customer_id=self.cust_a.pk,
                    payment_method=PaymentMethod.CREDIT,
                    generate_invoice=True,
                    due_date=self.today - timedelta(days=days_ago),
                    details=[
                        SaleDetailDto(
                            product_id=self.prod_a.pk,
                            quantity=Decimal(str(qty)),
                            unit_price=Decimal("100.00"),
                        )
                    ],
                    company_id=self.company_a.pk,
                ),
                self.user_a,
            )
            SaleService.complete_sale(sale, self.user_a)

        # Venta B aislada en Empresa B
        sale_b = SaleService.create_sale(
            SaleCreateDto(
                customer_id=self.cust_b.pk,
                payment_method=PaymentMethod.CREDIT,
                generate_invoice=True,
                due_date=self.today - timedelta(days=20),
                details=[
                    SaleDetailDto(
                        product_id=self.prod_b.pk,
                        quantity=Decimal("9.00"),
                        unit_price=Decimal("100.00"),
                    )
                ],
                company_id=self.company_b.pk,
            ),
            self.user_b,
        )
        SaleService.complete_sale(sale_b, self.user_b)

        # Compras en Empresa A: una con vencimiento 45d, otra sin vencimiento (issue_date=hoy-5d)
        pur_45 = PurchaseService.create_purchase(
            PurchaseCreateDTO(
                supplier_id=self.sup_a.pk,
                company_id=self.company_a.pk,
                issue_date=self.today - timedelta(days=60),
                notes="Compra vencida 45d",
                details=[
                    PurchaseDetailCreateDTO(
                        product_id=self.prod_a.pk,
                        quantity=Decimal("6.00"),
                        unit_price=Decimal("50.00"),
                    )
                ],
            )
        )
        PurchaseService.confirm_purchase(pur_45)
        PurchaseService.receive_purchase(pur_45, user=self.user_a)
        PurchaseService.complete_purchase(pur_45)
        Invoice.objects.filter(purchase=pur_45).update(
            due_date=self.today - timedelta(days=45)
        )

        pur_no_due = PurchaseService.create_purchase(
            PurchaseCreateDTO(
                supplier_id=self.sup_a.pk,
                company_id=self.company_a.pk,
                issue_date=self.today - timedelta(days=5),
                notes="Compra sin vencimiento",
                details=[
                    PurchaseDetailCreateDTO(
                        product_id=self.prod_a.pk,
                        quantity=Decimal("2.00"),
                        unit_price=Decimal("50.00"),
                    )
                ],
            )
        )
        PurchaseService.confirm_purchase(pur_no_due)

    def test_receivables_aging_buckets_and_isolation(self):
        self.client.force_authenticate(user=self.user_a)
        url = reverse("sales-receivables-aging")
        res = self.client.get(url, HTTP_X_COMPANY_ID=str(self.company_a.pk))
        self.assertEqual(res.status_code, status.HTTP_200_OK)

        data = res.data["data"]
        # 100 + 200 + 300 + 400 = 1000
        self.assertEqual(Decimal(data["total_pending"]), Decimal("1000.00"))
        self.assertEqual(Decimal(data["total_overdue"]), Decimal("1000.00"))
        self.assertEqual(data["total_documents"], 4)
        self.assertFalse(data["has_missing_due_dates"])

        by_bucket = {b["bucket"]: b for b in data["buckets"]}
        self.assertEqual(Decimal(by_bucket["0_30"]["amount"]), Decimal("100.00"))
        self.assertEqual(Decimal(by_bucket["0_30"]["percentage"]), Decimal("10.00"))
        self.assertEqual(Decimal(by_bucket["31_60"]["amount"]), Decimal("200.00"))
        self.assertEqual(Decimal(by_bucket["31_60"]["percentage"]), Decimal("20.00"))
        self.assertEqual(Decimal(by_bucket["61_90"]["amount"]), Decimal("300.00"))
        self.assertEqual(Decimal(by_bucket["61_90"]["percentage"]), Decimal("30.00"))
        self.assertEqual(Decimal(by_bucket["over_90"]["amount"]), Decimal("400.00"))
        self.assertEqual(Decimal(by_bucket["over_90"]["percentage"]), Decimal("40.00"))

        # Fecha de corte inválida -> 400
        bad = self.client.get(
            f"{url}?cutoff_date=invalid-date",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(bad.status_code, status.HTTP_400_BAD_REQUEST)

        # Aislamiento Empresa B
        self.client.force_authenticate(user=self.user_b)
        res_b = self.client.get(url, HTTP_X_COMPANY_ID=str(self.company_b.pk))
        self.assertEqual(res_b.status_code, status.HTTP_200_OK)
        self.assertEqual(Decimal(res_b.data["data"]["total_pending"]), Decimal("900.00"))
        self.assertEqual(res_b.data["data"]["total_documents"], 1)

    def test_payables_aging_does_not_invent_overdue_when_due_date_missing(self):
        self.client.force_authenticate(user=self.user_a)
        url = reverse("purchases-payables-aging")
        res = self.client.get(url, HTTP_X_COMPANY_ID=str(self.company_a.pk))
        self.assertEqual(res.status_code, status.HTTP_200_OK)

        data = res.data["data"]
        # 300 (45d vencida) + 100 (sin due_date) = 400 pendiente; solo 300 vencido
        self.assertEqual(Decimal(data["total_pending"]), Decimal("400.00"))
        self.assertEqual(Decimal(data["total_overdue"]), Decimal("300.00"))
        self.assertTrue(data["has_missing_due_dates"])
        self.assertEqual(data["without_due_date_count"], 1)
        self.assertEqual(Decimal(data["without_due_date_amount"]), Decimal("100.00"))

        by_bucket = {b["bucket"]: b for b in data["buckets"]}
        self.assertEqual(Decimal(by_bucket["31_60"]["amount"]), Decimal("300.00"))
        self.assertEqual(Decimal(by_bucket["0_30"]["amount"]), Decimal("100.00"))

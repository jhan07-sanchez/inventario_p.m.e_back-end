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
from apps.inventory.models import Inventory, InventoryMovement
from apps.inventory.services.inventory_service import InventoryService
from apps.products.models import Product
from apps.subscriptions.models import Plan
from apps.subscriptions.services.subscription_service import SubscriptionService
from apps.users.models import CompanyMembership, Role, User, UserRole


class InventoryKardexTests(TestCase):
    """
    Pruebas para el módulo Kardex de Inventario (GET /api/v1/inventory/movements/).
    """

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def setUp(self):
        cache.clear()
        self.client = APIClient()

        self.company_a = CompanyInfo.objects.create(
            business_name="Empresa A Kardex S.A.S.", tax_id="900700001-1"
        )
        self.company_b = CompanyInfo.objects.create(
            business_name="Empresa B Kardex S.A.S.", tax_id="900700002-2"
        )

        self.plan = Plan.objects.create(
            code="KARDEX_PLAN",
            name="Plan Kardex",
            price=Decimal("0.00"),
            billing_cycle=Plan.BillingCycle.MONTHLY,
            max_users=10,
            max_products=1000,
            max_invoices_per_month=1000,
            enabled_modules=["inventory", "products", "categories"],
            is_active=True,
        )
        SubscriptionService.assign_or_renew_plan(
            self.company_a, self.plan, duration_days=365
        )
        SubscriptionService.assign_or_renew_plan(
            self.company_b, self.plan, duration_days=365
        )

        self.role_view = Role.objects.create(
            role_name="kardex_view",
            permissions={"inventory.view": True, "inventory.movement": True},
        )
        self.role_none = Role.objects.create(
            role_name="kardex_none",
            permissions={"sales.view": True},
        )

        self.user_a = User.objects.create_user(
            username="kardex_a",
            password="Password123!",
            email="kardex_a@example.com",
            document_number="82000001",
        )
        UserRole.objects.create(user=self.user_a, role=self.role_view)
        CompanyMembership.objects.create(
            user=self.user_a,
            company=self.company_a,
            role=self.role_view,
            is_owner=True,
            is_active=True,
            status=CompanyMembership.MembershipStatus.ACTIVE,
        )

        self.user_none = User.objects.create_user(
            username="kardex_none",
            password="Password123!",
            email="kardex_none@example.com",
            document_number="82000002",
        )
        UserRole.objects.create(user=self.user_none, role=self.role_none)
        CompanyMembership.objects.create(
            user=self.user_none,
            company=self.company_a,
            role=self.role_none,
            is_active=True,
            status=CompanyMembership.MembershipStatus.ACTIVE,
        )

        self.user_b = User.objects.create_user(
            username="kardex_b",
            password="Password123!",
            email="kardex_b@example.com",
            document_number="82000003",
        )
        UserRole.objects.create(user=self.user_b, role=self.role_view)
        CompanyMembership.objects.create(
            user=self.user_b,
            company=self.company_b,
            role=self.role_view,
            is_owner=True,
            is_active=True,
            status=CompanyMembership.MembershipStatus.ACTIVE,
        )

        cat_a = Category.objects.create(company=self.company_a, name="Cat KA")
        cat_b = Category.objects.create(company=self.company_b, name="Cat KB")

        self.prod_a = Product.objects.create(
            company=self.company_a,
            code="KA-01",
            name="Tornillo Kardex",
            category=cat_a,
            purchase_price=Decimal("10.00"),
            sale_price=Decimal("20.00"),
        )
        self.inv_a = Inventory.objects.create(
            product=self.prod_a, current_stock=Decimal("0.00")
        )

        self.prod_b = Product.objects.create(
            company=self.company_b,
            code="KB-01",
            name="Producto B Privado",
            category=cat_b,
            purchase_price=Decimal("10.00"),
            sale_price=Decimal("20.00"),
        )
        self.inv_b = Inventory.objects.create(
            product=self.prod_b, current_stock=Decimal("0.00")
        )

        now = timezone.now()
        yesterday = now - timedelta(days=1)

        # Movimiento 1 (ayer): Entrada +50 (stock 0 -> 50)
        m1 = InventoryService.register_entry(
            self.inv_a,
            {"quantity": Decimal("50.00"), "reference": "Compra #10", "notes": "Stock inicial"},
            user=self.user_a,
        )
        InventoryMovement.objects.filter(pk=m1.pk).update(created_at=yesterday)

        # Movimientos de hoy con mismo timestamp (probar desempate estable por id_movement)
        m2 = InventoryService.register_exit(
            self.inv_a,
            {"quantity": Decimal("12.00"), "reference": "Venta #1", "notes": "Despacho venta"},
            user=self.user_a,
        )
        m3 = InventoryService.register_adjustment(
            self.inv_a,
            {"new_stock": Decimal("45.00"), "notes": "Conteo físico (+7)"},
            user=self.user_a,
        )
        m4 = InventoryService.register_exit(
            self.inv_a,
            {"quantity": Decimal("5.00"), "reference": "Venta #2", "notes": "Salida 2"},
            user=self.user_a,
        )
        InventoryMovement.objects.filter(pk__in=[m2.pk, m3.pk, m4.pk]).update(
            created_at=now
        )

        # Movimiento Empresa B
        InventoryService.register_entry(
            self.inv_b,
            {"quantity": Decimal("100.00"), "reference": "Compra #99"},
            user=self.user_b,
        )

    def test_kardex_chronological_balance_and_date_range(self):
        self.client.force_authenticate(user=self.user_a)
        url = reverse("inventory-kardex-list")

        # 1. Histórico completo del producto A
        res = self.client.get(
            f"{url}?product_id={self.prod_a.pk}&chronological=true&page_size=20",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        data = res.data["data"]
        results = data["results"]
        self.assertEqual(len(results), 4)
        self.assertEqual(
            [Decimal(r["running_balance"]) for r in results],
            [Decimal("50.00"), Decimal("38.00"), Decimal("45.00"), Decimal("40.00")],
        )
        summary = data["summary"]
        self.assertTrue(summary["has_product_scope"])
        self.assertEqual(Decimal(summary["initial_balance"]), Decimal("0.00"))
        # Entradas: 50 + 7 = 57; Salidas: 12 + 5 = 17; Final: 40
        self.assertEqual(Decimal(summary["total_entries"]), Decimal("57.00"))
        self.assertEqual(Decimal(summary["total_exits"]), Decimal("17.00"))
        self.assertEqual(Decimal(summary["final_balance"]), Decimal("40.00"))

        # 2. Filtrar desde hoy -> saldo inicial debe ser 50.00 (del movimiento de ayer)
        today_str = timezone.localdate().isoformat()
        res_today = self.client.get(
            f"{url}?product_id={self.prod_a.pk}&date_from={today_str}&chronological=true&page_size=20",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res_today.status_code, status.HTTP_200_OK)
        sum_today = res_today.data["data"]["summary"]
        self.assertEqual(Decimal(sum_today["initial_balance"]), Decimal("50.00"))
        self.assertEqual(Decimal(sum_today["total_entries"]), Decimal("7.00"))
        self.assertEqual(Decimal(sum_today["total_exits"]), Decimal("17.00"))
        self.assertEqual(Decimal(sum_today["final_balance"]), Decimal("40.00"))

        # 3. Filtrar por documento de origen y tipo
        res_doc = self.client.get(
            f"{url}?origin_document=Venta%20%231&movement_type=EXIT&page_size=20",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res_doc.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res_doc.data["data"]["results"]), 1)
        self.assertEqual(res_doc.data["data"]["results"][0]["origin_type"], "SALE")

    def test_kardex_multitenant_isolation_and_permissions(self):
        self.client.force_authenticate(user=self.user_a)
        url = reverse("inventory-kardex-list")

        # Empresa A no ve movimientos de Empresa B ni filtrando product_id de B
        res_cross = self.client.get(
            f"{url}?product_id={self.prod_b.pk}&page_size=20",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res_cross.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res_cross.data["data"]["results"]), 0)

        # Usuario sin permiso inventory.view -> 403
        self.client.force_authenticate(user=self.user_none)
        res_denied = self.client.get(
            url,
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res_denied.status_code, status.HTTP_403_FORBIDDEN)

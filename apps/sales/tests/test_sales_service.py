from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase

from apps.categories.models import Category
from apps.customers.models import Customer
from apps.inventory.models import Inventory
from apps.invoices.models import InvoiceTemplate
from apps.products.models import Product
from apps.sales.dto.sale_detail_dto import SaleDetailDto
from apps.sales.dto.sale_dto import SaleCreateDto
from apps.sales.models import Sale
from apps.sales.services.sale_service import SaleService
from apps.users.models import User


class SaleServiceTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(
            username="seller_user",
            password="testpassword123",
            email="seller@example.com",
            document_number="987654321",
        )
        self.category = Category.objects.create(
            name="General",
            description="Categoría general",
        )
        self.product = Product.objects.create(
            code="PRD-001",
            name="Laptop Gamer",
            category=self.category,
            purchase_price=Decimal("800.00"),
            sale_price=Decimal("1200.00"),
        )
        self.inventory = Inventory.objects.create(
            product=self.product,
            current_stock=Decimal("20.00"),
            minimum_stock=Decimal("2.00"),
        )
        self.customer = Customer.objects.create(
            document_type=Customer.DocumentType.CC,
            document_number="1020304050",
            first_name="Carlos",
            last_name="Gómez",
            email="carlos@example.com",
        )
        # Plantilla de factura por defecto requerida para completar ventas
        self.invoice_template = InvoiceTemplate.objects.create(
            name="Plantilla Factura Venta Estándar",
            document_type=InvoiceTemplate.DocumentType.SALE_INVOICE,
            is_default=True,
            is_active=True,
        )

    def test_create_sale_pending(self):
        """Crear una venta en estado PENDING sin descontar inventario aún."""
        dto = SaleCreateDto(
            customer_id=self.customer.pk,
            details=(
                SaleDetailDto(
                    product_id=self.product.pk,
                    quantity=Decimal("2.00"),
                    unit_price=Decimal("1200.00"),
                ),
            ),
            payment_method="CASH",
        )

        sale = SaleService.create_sale(dto=dto, user=self.user)

        self.assertEqual(sale.status, Sale.SaleStatus.PENDING)
        self.assertEqual(sale.customer, self.customer)
        self.assertEqual(sale.subtotal, Decimal("2400.00"))
        self.assertEqual(sale.total, Decimal("2400.00"))
        self.assertEqual(sale.details.count(), 1)

        # El inventario debe permanecer intacto hasta completar
        self.inventory.refresh_from_db()
        self.assertEqual(self.inventory.current_stock, Decimal("20.00"))

    def test_complete_sale_decrements_inventory(self):
        """Completar una venta debe cambiar su estado a COMPLETED y descontar stock."""
        dto = SaleCreateDto(
            customer_id=self.customer.pk,
            details=(
                SaleDetailDto(
                    product_id=self.product.pk,
                    quantity=Decimal("3.00"),
                    unit_price=Decimal("1200.00"),
                ),
            ),
            payment_method="CASH",
        )

        sale = SaleService.create_sale(dto=dto, user=self.user)
        completed_sale = SaleService.complete_sale(sale=sale, user=self.user)

        self.assertEqual(completed_sale.status, Sale.SaleStatus.COMPLETED)

        # El inventario debe haber disminuido en 3 unidades
        self.inventory.refresh_from_db()
        self.assertEqual(self.inventory.current_stock, Decimal("17.00"))

    def test_create_sale_consumer_final(self):
        """Una venta POS puede crearse sin cliente (Consumidor Final)."""
        dto = SaleCreateDto(
            customer_id=None,
            details=(
                SaleDetailDto(
                    product_id=self.product.pk,
                    quantity=Decimal("1.00"),
                    unit_price=Decimal("1200.00"),
                ),
            ),
            payment_method="CASH",
            amount_received=Decimal("1500.00"),
        )

        sale = SaleService.create_sale(dto=dto, user=self.user)

        self.assertIsNone(sale.customer)
        self.assertEqual(sale.total, Decimal("1200.00"))
        self.assertEqual(sale.change_amount, Decimal("300.00"))

    def test_create_sale_without_details_raises_error(self):
        """No se puede crear una venta sin líneas de detalle."""
        dto = SaleCreateDto(
            customer_id=self.customer.pk,
            details=(),
        )

        with self.assertRaises(Exception):
            SaleService.create_sale(dto=dto, user=self.user)

    def test_quick_sale_without_stock_allowed_when_allow_negative_stock_enabled(self):
        """
        Regresión: Si ALLOW_NEGATIVE_STOCK=True para la empresa, quick_sale debe
        permitir vender un producto con stock en 0 dejando current_stock negativo.
        """
        from django.core.exceptions import ValidationError

        from apps.cash.models.cash_register import CashRegister
        from apps.cash.models.cash_session import CashSession
        from apps.categories.models import Category
        from apps.company_info.models import CompanyInfo
        from apps.configuration.models import CompanyParameter

        company = CompanyInfo.objects.create(
            business_name="POS Negative Stock Corp",
            trade_name="NegStock",
            tax_id="900888999-1",
        )
        category = Category.objects.create(
            company=company,
            name="NegStock Cat",
            description="Cat test",
        )
        product = Product.objects.create(
            company=company,
            code="NEG-001",
            name="Producto Sin Stock",
            category=category,
            purchase_price=Decimal("800.00"),
            sale_price=Decimal("1200.00"),
        )
        inventory = Inventory.objects.create(
            product=product,
            current_stock=Decimal("0.00"),
            minimum_stock=Decimal("2.00"),
        )

        register = CashRegister.objects.create(
            company=company,
            name="Caja POS Test",
        )
        CashSession.objects.create(
            company=company,
            cash_register=register,
            user=self.user,
            opening_balance=Decimal("0.00"),
            status=CashSession.SessionStatus.OPEN,
        )

        # 1. Con ALLOW_NEGATIVE_STOCK = False (por defecto), debe rechazar la venta
        dto = SaleCreateDto(
            company_id=company.pk,
            customer_id=None,
            details=(
                SaleDetailDto(
                    product_id=product.pk,
                    quantity=Decimal("2.00"),
                    unit_price=Decimal("1200.00"),
                ),
            ),
            payment_method="CASH",
            amount_received=Decimal("3000.00"),
            generate_invoice=False,
        )
        with self.assertRaises(ValidationError):
            SaleService.quick_sale(dto=dto, user=self.user)

        # 2. Al activar ALLOW_NEGATIVE_STOCK = True, la venta POS debe completarse
        CompanyParameter.objects.create(
            company=company,
            key="ALLOW_NEGATIVE_STOCK",
            value="true",
            data_type=CompanyParameter.DataType.BOOLEAN,
            category="INVENTORY",
        )

        sale = SaleService.quick_sale(dto=dto, user=self.user)
        self.assertEqual(sale.status, Sale.SaleStatus.COMPLETED)

        inventory.refresh_from_db()
        self.assertEqual(inventory.current_stock, Decimal("-2.00"))

        # 3. Al vender otra unidad con stock ya negativo (-2 -> -3), también debe permitirlo
        dto_second = SaleCreateDto(
            company_id=company.pk,
            customer_id=None,
            details=(
                SaleDetailDto(
                    product_id=product.pk,
                    quantity=Decimal("1.00"),
                    unit_price=Decimal("1200.00"),
                ),
            ),
            payment_method="CASH",
            amount_received=Decimal("1500.00"),
            generate_invoice=False,
        )
        sale_second = SaleService.quick_sale(dto=dto_second, user=self.user)
        self.assertEqual(sale_second.status, Sale.SaleStatus.COMPLETED)

        inventory.refresh_from_db()
        self.assertEqual(inventory.current_stock, Decimal("-3.00"))

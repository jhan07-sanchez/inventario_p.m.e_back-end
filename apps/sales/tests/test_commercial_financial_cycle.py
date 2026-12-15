from datetime import timedelta
from decimal import Decimal

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.cash.dto.cash_session_dto import CashSessionCloseDto, CashSessionOpenDto
from apps.cash.models import CashMovement, CashRegister
from apps.cash.services.cash_session_service import CashSessionService
from apps.categories.models import Category
from apps.company_info.models import CompanyInfo
from apps.core.enums import PaymentMethod
from apps.core.exceptions.custom_exceptions import (
    InvalidFinancialMovementStateException,
    InvalidInvoiceTransitionException,
    InvalidSaleTransitionException,
)
from apps.core.models import AuditLog
from apps.customers.models import Customer
from apps.finance.models import FinancialAccount, FinancialMovement
from apps.finance.selectors.finance_dashboard_selector import FinanceDashboardSelector
from apps.finance.services.financial_movement_service import FinancialMovementService
from apps.inventory.models import Inventory
from apps.invoices.models import Invoice, InvoiceTemplate
from apps.invoices.services.invoice_service import InvoiceService
from apps.products.models import Product
from apps.sales.dto.sale_detail_dto import SaleDetailDto
from apps.sales.dto.sale_dto import SaleCreateDto
from apps.sales.models import Sale
from apps.sales.services.sale_payment_service import SalePaymentService
from apps.sales.services.sale_service import SaleService
from apps.subscriptions.models import Plan
from apps.subscriptions.services.subscription_service import SubscriptionService
from apps.users.models import CompanyMembership, Role, User, UserRole


class CommercialFinancialCycleTests(TestCase):
    """
    Pruebas integrales del ciclo comercial y financiero multiempresa:
    - Máquina de estados, permisos granulares y motivo obligatorio en anulaciones
    - Reversión atómica de inventario, documentos (POS_TICKET y SALE_INVOICE), pagos, caja y tesorería
    - Protección de turnos de caja cerrados (compensación vía Tesorería sin alterar historial)
    - Guardias cruzadas en Tesorería y Facturación
    - Consecutivos independientes por empresa (CompanySequenceService)
    - Cartera, ventas a crédito (incluyendo POS_TICKET), abonos parciales/totales y reversión de abonos
    - Aislamiento multiempresa e idempotencia HTTP
    """

    def setUp(self):
        cache.clear()
        self.plan = Plan.objects.create(
            code="ERP_CYCLE_PRO",
            name="Plan ERP Completo",
            price=Decimal("0.00"),
            billing_cycle=Plan.BillingCycle.MONTHLY,
            max_users=20,
            max_products=5000,
            max_invoices_per_month=5000,
            enabled_modules=[
                "sales",
                "invoices",
                "cash",
                "finance",
                "inventory",
                "products",
                "categories",
                "customers",
            ],
            is_active=True,
        )

        # Empresa A
        self.company_a = CompanyInfo.objects.create(
            business_name="Ferretería Alpha S.A.S.",
            tax_id="900555001-1",
        )
        SubscriptionService.assign_or_renew_plan(
            self.company_a, self.plan, duration_days=365
        )

        # Empresa B (para aislamiento multiempresa)
        self.company_b = CompanyInfo.objects.create(
            business_name="Ferretería Beta S.A.S.",
            tax_id="900555002-2",
        )
        SubscriptionService.assign_or_renew_plan(
            self.company_b, self.plan, duration_days=365
        )

        # Roles y Usuarios Empresa A
        self.role_seller = Role.objects.create(
            role_name="cajero_sin_anulacion",
            permissions={
                "sales.view": True,
                "sales.create": True,
                "sales.update": True,
                "sales.complete": True,
                "invoices.view": True,
                "cash.view": True,
                "cash.open": True,
                "cash.close": True,
                "finance.view": True,
            },
        )
        self.role_supervisor = Role.objects.create(
            role_name="supervisor_con_anulacion",
            permissions={
                **self.role_seller.permissions,
                "sales.cancel": True,
                "finance.update": True,
            },
        )

        self.seller = User.objects.create_user(
            username="alpha_seller",
            password="Password123!",
            email="seller_a@example.com",
            document_number="40000001",
        )
        UserRole.objects.create(user=self.seller, role=self.role_seller)
        CompanyMembership.objects.create(
            user=self.seller,
            company=self.company_a,
            role=self.role_seller,
            is_owner=False,
            is_active=True,
            status=CompanyMembership.MembershipStatus.ACTIVE,
        )

        self.supervisor = User.objects.create_user(
            username="alpha_supervisor",
            password="Password123!",
            email="sup_a@example.com",
            document_number="40000002",
        )
        UserRole.objects.create(user=self.supervisor, role=self.role_supervisor)
        CompanyMembership.objects.create(
            user=self.supervisor,
            company=self.company_a,
            role=self.role_supervisor,
            is_owner=True,
            is_active=True,
            status=CompanyMembership.MembershipStatus.ACTIVE,
        )

        # Usuario Empresa B
        self.user_b = User.objects.create_user(
            username="beta_supervisor",
            password="Password123!",
            email="sup_b@example.com",
            document_number="40000003",
        )
        UserRole.objects.create(user=self.user_b, role=self.role_supervisor)
        CompanyMembership.objects.create(
            user=self.user_b,
            company=self.company_b,
            role=self.role_supervisor,
            is_owner=True,
            is_active=True,
            status=CompanyMembership.MembershipStatus.ACTIVE,
        )

        # Plantillas Empresa A y Empresa B
        self.tpl_a_inv = InvoiceTemplate.objects.create(
            company=self.company_a,
            name="Factura Formal A",
            document_type=InvoiceTemplate.DocumentType.SALE_INVOICE,
            is_default=True,
            is_active=True,
        )
        self.tpl_a_pos = InvoiceTemplate.objects.create(
            company=self.company_a,
            name="Ticket POS A",
            document_type=InvoiceTemplate.DocumentType.POS_TICKET,
            is_default=True,
            is_active=True,
        )
        self.tpl_b_inv = InvoiceTemplate.objects.create(
            company=self.company_b,
            name="Factura Formal B",
            document_type=InvoiceTemplate.DocumentType.SALE_INVOICE,
            is_default=True,
            is_active=True,
        )
        self.tpl_b_pos = InvoiceTemplate.objects.create(
            company=self.company_b,
            name="Ticket POS B",
            document_type=InvoiceTemplate.DocumentType.POS_TICKET,
            is_default=True,
            is_active=True,
        )

        # Catálogo Empresa A y Empresa B
        self.cat_a = Category.objects.create(
            company=self.company_a, name="Herramientas A"
        )
        self.prod_a = Product.objects.create(
            company=self.company_a,
            code="FER-001",
            name="Taladro Percutor",
            category=self.cat_a,
            purchase_price=Decimal("100000.00"),
            sale_price=Decimal("150000.00"),
        )
        self.inv_a = Inventory.objects.create(
            product=self.prod_a,
            current_stock=Decimal("20.00"),
            minimum_stock=Decimal("2.00"),
        )

        self.cat_b = Category.objects.create(
            company=self.company_b, name="Herramientas B"
        )
        self.prod_b = Product.objects.create(
            company=self.company_b,
            code="FER-B01",
            name="Pulidora Beta",
            category=self.cat_b,
            purchase_price=Decimal("80000.00"),
            sale_price=Decimal("120000.00"),
        )
        self.inv_b = Inventory.objects.create(
            product=self.prod_b,
            current_stock=Decimal("10.00"),
            minimum_stock=Decimal("1.00"),
        )

        # Clientes
        self.customer_a = Customer.objects.create(
            company=self.company_a,
            document_type=Customer.DocumentType.CC,
            document_number="109000111",
            first_name="Juan",
            last_name="Pérez",
        )
        self.customer_b = Customer.objects.create(
            company=self.company_b,
            document_type=Customer.DocumentType.NIT,
            document_number="900888777",
            business_name="Constructora Beta S.A.S.",
        )

        # Tesorería y Caja Empresa A
        self.cash_account_a = FinancialAccount.objects.create(
            company=self.company_a,
            name="Caja General Alpha",
            account_type=FinancialAccount.AccountType.CASH,
            initial_balance=Decimal("1000000.00"),
            current_balance=Decimal("1000000.00"),
        )
        self.bank_account_a = FinancialAccount.objects.create(
            company=self.company_a,
            name="Banco Alpha",
            account_type=FinancialAccount.AccountType.BANK,
            initial_balance=Decimal("5000000.00"),
            current_balance=Decimal("5000000.00"),
        )
        self.register_a = CashRegister.objects.create(
            company=self.company_a, name="Caja POS Alpha"
        )
        self.session_a = CashSessionService.open_session(
            CashSessionOpenDto(
                cash_register_id=self.register_a.pk,
                opening_balance=Decimal("50000.00"),
            ),
            self.supervisor,
        )

        # API Client autenticado como supervisor Alpha por defecto
        self.client = APIClient()
        self._authenticate_client(self.client, "alpha_supervisor", self.company_a.pk)

    def _authenticate_client(self, client: APIClient, username: str, company_id: int):
        res = client.post(
            reverse("auth-login"),
            {"username": username, "password": "Password123!"},
        )
        token = res.data["data"]["access_token"]
        client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {token}",
            HTTP_X_COMPANY_ID=str(company_id),
        )

    def test_state_machine_and_mandatory_reason_with_audit_trail(self):
        """
        Verifica máquina de estados, rechazo de motivo < 5 caracteres y registro en
        AuditLog + notas + simple_history sin reactivar ventas anuladas.
        """
        sale = SaleService.create_sale(
            SaleCreateDto(
                customer_id=self.customer_a.pk,
                details=(
                    SaleDetailDto(
                        product_id=self.prod_a.pk,
                        quantity=Decimal("1.00"),
                        unit_price=Decimal("150000.00"),
                    ),
                ),
                payment_method=PaymentMethod.CASH,
                generate_invoice=False,
            ),
            self.seller,
        )
        self.assertEqual(sale.status, Sale.SaleStatus.PENDING)

        # Motivo vacío o < 5 caracteres debe rechazarse
        with self.assertRaises(ValidationError):
            SaleService.cancel_sale(sale, self.seller, reason="   abc ")

        # Cancelación válida en PENDING
        SaleService.cancel_sale(
            sale, self.seller, reason="  Cliente desistió de la compra  "
        )
        sale.refresh_from_db()
        self.assertEqual(sale.status, Sale.SaleStatus.CANCELLED)
        self.assertIn("Cliente desistió de la compra", sale.notes)
        self.assertTrue(
            AuditLog.objects.filter(
                company=self.company_a, path__contains=f"sales/{sale.pk}/cancel"
            ).exists()
        )
        self.assertGreaterEqual(sale.history.count(), 2)

        # Prohibido volver a completar o volver a anular una venta CANCELLED
        with self.assertRaises(InvalidSaleTransitionException):
            SaleService.complete_sale(sale, self.supervisor)
        with self.assertRaises(InvalidSaleTransitionException):
            SaleService.cancel_sale(sale, self.supervisor, reason="Intento repetido")

    def test_granular_permissions_for_completed_vs_pending_cancellation_api(self):
        """
        sales.update permite cancelar PENDING, pero anular COMPLETED exige sales.cancel.
        """
        pending_sale = SaleService.create_sale(
            SaleCreateDto(
                customer_id=self.customer_a.pk,
                details=(
                    SaleDetailDto(
                        product_id=self.prod_a.pk,
                        quantity=Decimal("1.00"),
                        unit_price=Decimal("150000.00"),
                    ),
                ),
                payment_method=PaymentMethod.TRANSFER,
            ),
            self.seller,
        )
        completed_sale = SaleService.quick_sale(
            SaleCreateDto(
                customer_id=self.customer_a.pk,
                details=(
                    SaleDetailDto(
                        product_id=self.prod_a.pk,
                        quantity=Decimal("1.00"),
                        unit_price=Decimal("150000.00"),
                    ),
                ),
                payment_method=PaymentMethod.TRANSFER,
                sale_type=Sale.SaleType.POS,
                generate_invoice=False,
            ),
            self.supervisor,
        )

        seller_client = APIClient()
        self._authenticate_client(seller_client, "alpha_seller", self.company_a.pk)

        # 1. Cajero sin sales.cancel puede cancelar PENDING con motivo >= 5 chars
        res_pending = seller_client.post(
            reverse("sales-cancel", kwargs={"pk": pending_sale.pk}),
            {"reason": "Error al digitar pedido pendiente"},
            format="json",
            HTTP_IDEMPOTENCY_KEY="cancel-pending-key-1",
        )
        self.assertEqual(res_pending.status_code, status.HTTP_200_OK)

        # 2. Cajero sin sales.cancel NO puede anular COMPLETED (403)
        res_forbidden = seller_client.post(
            reverse("sales-cancel", kwargs={"pk": completed_sale.pk}),
            {"reason": "Intento sin permiso sales.cancel"},
            format="json",
            HTTP_IDEMPOTENCY_KEY="cancel-completed-forbid-1",
        )
        self.assertEqual(res_forbidden.status_code, status.HTTP_403_FORBIDDEN)

        # 3. Motivo corto retorna 400 desde serializer
        res_bad_reason = self.client.post(
            reverse("sales-cancel", kwargs={"pk": completed_sale.pk}),
            {"reason": " mal "},
            format="json",
            HTTP_IDEMPOTENCY_KEY="cancel-completed-bad-reason",
        )
        self.assertEqual(res_bad_reason.status_code, status.HTTP_400_BAD_REQUEST)

        # 4. Supervisor con sales.cancel sí anula COMPLETED
        res_ok = self.client.post(
            reverse("sales-cancel", kwargs={"pk": completed_sale.pk}),
            {"reason": "Devolución total autorizada por gerencia"},
            format="json",
            HTTP_IDEMPOTENCY_KEY="cancel-completed-ok-1",
        )
        self.assertEqual(res_ok.status_code, status.HTTP_200_OK)

    def test_atomic_cancellation_and_closed_cash_session_preservation(self):
        """
        Anular una venta en efectivo DESPUÉS de cerrar caja NO altera la sesión cerrada
        y genera la compensación en Tesorería + anula documentos + reintegra stock.
        También verifica bloqueos cruzados en Invoice y FinancialMovement.
        """
        initial_cash_acc_balance = self.cash_account_a.current_balance
        sale = SaleService.quick_sale(
            SaleCreateDto(
                customer_id=self.customer_a.pk,
                details=(
                    SaleDetailDto(
                        product_id=self.prod_a.pk,
                        quantity=Decimal("2.00"),
                        unit_price=Decimal("150000.00"),
                    ),
                ),
                payment_method=PaymentMethod.CASH,
                amount_received=Decimal("300000.00"),
                sale_type=Sale.SaleType.POS,
                generate_invoice=False,
            ),
            self.supervisor,
        )
        self.inv_a.refresh_from_db()
        self.assertEqual(self.inv_a.current_stock, Decimal("18.00"))

        doc = Invoice.objects.get(sale=sale)
        self.assertEqual(doc.document_type, Invoice.DocumentType.POS_TICKET)
        self.assertEqual(doc.status, Invoice.Status.ISSUED)

        fin_mov = FinancialMovement.objects.get(
            origin_type=FinancialMovement.OriginType.SALE, origin_id=sale.pk
        )

        # Guardias cruzadas: no permitir manipular directamente desde Finanzas ni Facturación
        with self.assertRaises(InvalidFinancialMovementStateException):
            FinancialMovementService.reverse_movement(
                fin_mov.pk,
                reason="Intento manual ilícito",
                user=self.supervisor,
            )
        with self.assertRaises(InvalidInvoiceTransitionException):
            InvoiceService.cancel_invoice(doc, reason="Intento manual")
        with self.assertRaises(InvalidInvoiceTransitionException):
            InvoiceService.deactivate_invoice(doc)

        # Cerrar sesión de caja antes de anular la venta
        self.session_a.refresh_from_db()
        closed_session = CashSessionService.close_session(
            self.session_a,
            CashSessionCloseDto(counted_balance=self.session_a.expected_balance),
        )
        expected_at_close = closed_session.expected_balance
        cash_movements_at_close = CashMovement.objects.filter(
            cash_session=closed_session
        ).count()

        # Anular venta con caja ya cerrada
        SaleService.cancel_sale(
            sale,
            self.supervisor,
            reason="Anulación posterior al cierre de turno",
        )

        # 1. Sesión cerrada intacta
        closed_session.refresh_from_db()
        self.assertEqual(closed_session.expected_balance, expected_at_close)
        self.assertEqual(
            CashMovement.objects.filter(cash_session=closed_session).count(),
            cash_movements_at_close,
        )

        # 2. Inventario devuelto
        self.inv_a.refresh_from_db()
        self.assertEqual(self.inv_a.current_stock, Decimal("20.00"))

        # 3. Ticket POS anulado con motivo
        doc.refresh_from_db()
        self.assertEqual(doc.status, Invoice.Status.CANCELLED)
        self.assertIn("Anulación posterior al cierre", doc.notes)

        # 4. Tesorería compensada exactamente a saldo inicial
        self.cash_account_a.refresh_from_db()
        self.assertEqual(self.cash_account_a.current_balance, initial_cash_acc_balance)
        self.assertTrue(
            FinancialMovement.objects.filter(
                reversal_of=fin_mov,
                movement_type=FinancialMovement.MovementType.OUTFLOW,
            ).exists()
        )

    def test_company_independent_sequential_numbering(self):
        """
        Verifica consecutivos independientes por empresa y tipo documental vía CompanySequenceService.
        """
        register_b = CashRegister.objects.create(
            company=self.company_b, name="Caja POS Beta"
        )
        CashSessionService.open_session(
            CashSessionOpenDto(
                cash_register_id=register_b.pk,
                opening_balance=Decimal("10000.00"),
            ),
            self.user_b,
        )

        sale_a1 = SaleService.quick_sale(
            SaleCreateDto(
                customer_id=self.customer_a.pk,
                details=(
                    SaleDetailDto(
                        product_id=self.prod_a.pk,
                        quantity=Decimal("1.00"),
                        unit_price=Decimal("150000.00"),
                    ),
                ),
                payment_method=PaymentMethod.TRANSFER,
                sale_type=Sale.SaleType.POS,
                generate_invoice=True,
            ),
            self.supervisor,
        )
        sale_b1 = SaleService.quick_sale(
            SaleCreateDto(
                customer_id=self.customer_b.pk,
                details=(
                    SaleDetailDto(
                        product_id=self.prod_b.pk,
                        quantity=Decimal("1.00"),
                        unit_price=Decimal("120000.00"),
                    ),
                ),
                payment_method=PaymentMethod.TRANSFER,
                sale_type=Sale.SaleType.POS,
                generate_invoice=True,
            ),
            self.user_b,
        )
        inv_a1 = Invoice.objects.get(sale=sale_a1)
        inv_b1 = Invoice.objects.get(sale=sale_b1)
        self.assertEqual(inv_a1.invoice_number, "FAC-000001")
        self.assertEqual(inv_b1.invoice_number, "FAC-000001")

    def test_credit_sale_receivables_collections_pos_ticket_and_idempotency(self):
        """
        Prueba completa de cartera:
        - Venta a crédito exige cliente
        - Venta a crédito con POS_TICKET aparece en /receivables/ y FinanceDashboardSelector
        - Abono parcial -> saldo y estado PARTIAL
        - Sobrepago rechazado
        - Reversión de abono restaura saldo y compensa Tesorería
        - Idempotencia en /pay/ evita cobro duplicado
        - Aislamiento multiempresa entre Empresa A y Empresa B
        """
        with self.assertRaises(ValidationError):
            SaleService.create_sale(
                SaleCreateDto(
                    customer_id=None,
                    details=(
                        SaleDetailDto(
                            product_id=self.prod_a.pk,
                            quantity=Decimal("1.00"),
                            unit_price=Decimal("150000.00"),
                        ),
                    ),
                    payment_method=PaymentMethod.CREDIT,
                ),
                self.supervisor,
            )

        past_due = timezone.localdate() - timedelta(days=3)
        pos_credit_sale = SaleService.quick_sale(
            SaleCreateDto(
                customer_id=self.customer_a.pk,
                details=(
                    SaleDetailDto(
                        product_id=self.prod_a.pk,
                        quantity=Decimal("2.00"),
                        unit_price=Decimal("150000.00"),
                    ),
                ),
                payment_method=PaymentMethod.CREDIT,
                due_date=past_due,
                sale_type=Sale.SaleType.POS,
                generate_invoice=False,
            ),
            self.supervisor,
        )
        self.assertEqual(pos_credit_sale.total, Decimal("300000.00"))
        doc = Invoice.objects.get(sale=pos_credit_sale)
        self.assertEqual(doc.document_type, Invoice.DocumentType.POS_TICKET)
        self.assertEqual(doc.due_date, past_due)

        # Dashboard financiero incluye POS_TICKET en cuentas por cobrar y cartera vencida
        metrics = FinanceDashboardSelector.get_dashboard_metrics(
            company_id=self.company_a.pk
        )
        self.assertEqual(
            Decimal(metrics["obligations"]["accounts_receivable"]),
            Decimal("300000.00"),
        )
        self.assertEqual(
            Decimal(metrics["obligations"]["overdue_receivables"]),
            Decimal("300000.00"),
        )

        # Endpoint /receivables/ incluye la venta POS a crédito y filtra por vencida/cliente
        recv_res = self.client.get(
            reverse("sales-receivables"),
            {"overdue": "true", "customer_id": self.customer_a.pk},
        )
        self.assertEqual(recv_res.status_code, status.HTTP_200_OK)
        self.assertEqual(len(recv_res.data["data"]["results"]), 1)
        self.assertEqual(
            recv_res.data["data"]["results"][0]["financial_status"], "OVERDUE"
        )

        # Abono parcial vía API con Idempotency-Key (repetido debe ser idempotente)
        pay_url = reverse("sales-pay", kwargs={"pk": pos_credit_sale.pk})
        pay_body = {
            "amount": "120000.00",
            "payment_method": PaymentMethod.TRANSFER,
            "reference": "TRF-001",
            "financial_account_id": self.bank_account_a.pk,
        }
        r1 = self.client.post(
            pay_url,
            pay_body,
            format="json",
            HTTP_IDEMPOTENCY_KEY="abono-idemp-1",
        )
        r2 = self.client.post(
            pay_url,
            pay_body,
            format="json",
            HTTP_IDEMPOTENCY_KEY="abono-idemp-1",
        )
        self.assertEqual(r1.status_code, status.HTTP_201_CREATED)
        self.assertEqual(r2.status_code, status.HTTP_201_CREATED)
        self.assertEqual(r1.data["data"]["payment_id"], r2.data["data"]["payment_id"])
        self.assertEqual(
            Decimal(r1.data["data"]["pending_balance"]), Decimal("180000.00")
        )
        self.assertEqual(r1.data["data"]["financial_status"], "PARTIAL")

        # Sobrepago rechazado
        over_res = self.client.post(
            pay_url,
            {
                "amount": "200000.00",
                "payment_method": PaymentMethod.TRANSFER,
                "financial_account_id": self.bank_account_a.pk,
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY="abono-overpay-1",
        )
        self.assertEqual(over_res.status_code, status.HTTP_400_BAD_REQUEST)

        # Empresa B no puede abonar ni consultar cartera de Empresa A
        client_b = APIClient()
        self._authenticate_client(client_b, "beta_supervisor", self.company_b.pk)
        cross_res = client_b.get(
            reverse("sales-payments", kwargs={"pk": pos_credit_sale.pk})
        )
        self.assertEqual(cross_res.status_code, status.HTTP_404_NOT_FOUND)

        # Reversar el abono parcial restaura el saldo pendiente a $300,000
        payment_id = r1.data["data"]["payment_id"]
        rev_res = self.client.post(
            reverse(
                "sales-reverse-payment",
                kwargs={"pk": pos_credit_sale.pk, "payment_id": payment_id},
            ),
            {"reason": "Transferencia devuelta por el banco"},
            format="json",
            HTTP_IDEMPOTENCY_KEY="rev-abono-1",
        )
        self.assertEqual(rev_res.status_code, status.HTTP_200_OK)
        self.assertEqual(
            Decimal(rev_res.data["data"]["pending_balance"]), Decimal("300000.00")
        )

        # Liquidación total posterior
        r_full = self.client.post(
            pay_url,
            {
                "amount": "300000.00",
                "payment_method": PaymentMethod.CASH,
                "reference": "LIQ-FINAL",
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY="abono-full-1",
        )
        self.assertEqual(r_full.status_code, status.HTTP_201_CREATED)
        self.assertTrue(r_full.data["data"]["is_fully_paid"])
        self.assertEqual(r_full.data["data"]["financial_status"], "PAID")

        summary = SalePaymentService.get_sale_payment_summary(pos_credit_sale.pk)
        self.assertEqual(Decimal(summary["pending_balance"]), Decimal("0.00"))

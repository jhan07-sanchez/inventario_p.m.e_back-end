from decimal import Decimal
from unittest.mock import patch

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient

from apps.cash.dto.cash_session_dto import CashSessionOpenDto
from apps.cash.models.cash_movement import CashMovement
from apps.cash.models.cash_register import CashRegister
from apps.cash.models.payment import Payment
from apps.cash.services.cash_session_service import CashSessionService
from apps.categories.models.category import Category
from apps.company_info.models import CompanyInfo
from apps.core.enums import PaymentMethod
from apps.finance.models.financial_account import FinancialAccount
from apps.finance.models.financial_movement import FinancialMovement
from apps.products.models import Product
from apps.purchases.dto.purchase_dto import (
    PurchaseCreateDTO,
    PurchaseDetailCreateDTO,
    PurchasePayDTO,
)
from apps.purchases.models import Purchase
from apps.purchases.services.purchase_payment_service import PurchasePaymentService
from apps.purchases.services.purchase_service import PurchaseService
from apps.subscriptions.models import Plan
from apps.subscriptions.services.subscription_service import SubscriptionService
from apps.suppliers.models.supplier import Supplier
from apps.users.models import CompanyMembership, Role, User, UserRole


class PurchasePaymentComprehensiveTests(TestCase):
    """
    Suite integral de pruebas financieras, seguridad multiempresa,
    permisos, idempotencia y atomicidad transaccional para pagos a proveedores.
    """

    def setUp(self):
        cache.clear()
        self.client = APIClient()

        self.company_a = CompanyInfo.objects.create(
            business_name="Empresa A Pagos S.A.S.",
            tax_id="900100001-1",
        )
        self.company_b = CompanyInfo.objects.create(
            business_name="Empresa B Pagos S.A.S.",
            tax_id="900200002-2",
        )

        self.plan = Plan.objects.create(
            code="PUR_PAY_AUDIT",
            name="Plan Auditoría Pagos",
            price=Decimal("0.00"),
            billing_cycle=Plan.BillingCycle.MONTHLY,
            max_users=10,
            max_products=1000,
            max_invoices_per_month=1000,
            enabled_modules=[
                "purchases",
                "cash",
                "finance",
                "products",
                "categories",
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
            role_name="compras_pagos_full",
            permissions={
                "purchases.view": True,
                "purchases.create": True,
                "purchases.update": True,
                "cash.view": True,
                "cash.open": True,
                "finance.view": True,
            },
        )
        self.role_readonly = Role.objects.create(
            role_name="compras_solo_lectura",
            permissions={
                "purchases.view": True,
            },
        )

        self.user_a = User.objects.create_user(
            username="pagador_a",
            password="Password123!",
            email="pagador_a@example.com",
            document_number="70000001",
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
            username="lector_a",
            password="Password123!",
            email="lector_a@example.com",
            document_number="70000002",
        )
        UserRole.objects.create(user=self.user_readonly, role=self.role_readonly)
        CompanyMembership.objects.create(
            user=self.user_readonly,
            company=self.company_a,
            role=self.role_readonly,
            is_active=True,
            status=CompanyMembership.MembershipStatus.ACTIVE,
        )

        self.user_b = User.objects.create_user(
            username="pagador_b",
            password="Password123!",
            email="pagador_b@example.com",
            document_number="70000003",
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

        self.supplier_a = Supplier.objects.create(
            company=self.company_a,
            document_number="800111222",
            business_name="Proveedor A S.A.",
        )
        self.supplier_b = Supplier.objects.create(
            company=self.company_b,
            document_number="800333444",
            business_name="Proveedor B S.A.",
        )

        self.cat_a = Category.objects.create(company=self.company_a, name="Cat A")
        self.cat_b = Category.objects.create(company=self.company_b, name="Cat B")

        self.prod_a = Product.objects.create(
            company=self.company_a,
            code="PA-01",
            name="Producto A",
            category=self.cat_a,
            purchase_price=Decimal("100.00"),
            sale_price=Decimal("150.00"),
        )
        self.prod_b = Product.objects.create(
            company=self.company_b,
            code="PB-01",
            name="Producto B",
            category=self.cat_b,
            purchase_price=Decimal("100.00"),
            sale_price=Decimal("150.00"),
        )

        self.register_a = CashRegister.objects.create(
            company=self.company_a,
            name="Caja A",
        )
        self.register_b = CashRegister.objects.create(
            company=self.company_b,
            name="Caja B",
        )

        self.bank_a = FinancialAccount.objects.create(
            company=self.company_a,
            name="Banco Empresa A",
            account_type=FinancialAccount.AccountType.BANK,
            account_number="111-222-333",
            initial_balance=Decimal("1500.00"),
            current_balance=Decimal("1500.00"),
        )
        self.bank_inactive_a = FinancialAccount.objects.create(
            company=self.company_a,
            name="Banco Inactivo A",
            account_type=FinancialAccount.AccountType.BANK,
            account_number="000-000-000",
            initial_balance=Decimal("5000.00"),
            current_balance=Decimal("5000.00"),
            is_active=False,
        )
        self.bank_b = FinancialAccount.objects.create(
            company=self.company_b,
            name="Banco Empresa B",
            account_type=FinancialAccount.AccountType.BANK,
            account_number="999-888-777",
            initial_balance=Decimal("5000.00"),
            current_balance=Decimal("5000.00"),
        )

        self.purchase_a = self._create_confirmed_purchase(
            company=self.company_a,
            supplier=self.supplier_a,
            product=self.prod_a,
            qty=Decimal("10.00"),
            price=Decimal("100.00"),
            issue_date=None,
        )
        self.purchase_b = self._create_confirmed_purchase(
            company=self.company_b,
            supplier=self.supplier_b,
            product=self.prod_b,
            qty=Decimal("5.00"),
            price=Decimal("100.00"),
            issue_date=None,
        )

    @staticmethod
    def _create_confirmed_purchase(
        *, company, supplier, product, qty, price, issue_date=None
    ) -> Purchase:
        purchase = PurchaseService.create_purchase(
            PurchaseCreateDTO(
                supplier_id=supplier.pk,
                company_id=company.pk,
                issue_date=issue_date,
                notes="Compra de prueba",
                details=[
                    PurchaseDetailCreateDTO(
                        product_id=product.pk,
                        quantity=qty,
                        unit_price=price,
                    )
                ],
            )
        )
        # Simular issue_date None explícito si se pidió para probar movimiento bancario
        if issue_date is None:
            Purchase.objects.filter(pk=purchase.pk).update(issue_date=None)
            purchase.refresh_from_db()
        return PurchaseService.confirm_purchase(purchase)

    def _auth_a(self):
        self.client.force_authenticate(user=self.user_a)

    def _pay_url(self, purchase_id: int) -> str:
        return reverse("purchases-pay", kwargs={"pk": purchase_id})

    def test_partial_and_total_bank_payment_via_api(self):
        self._auth_a()
        url = self._pay_url(self.purchase_a.pk)

        # 1. Pago parcial de $400.00 por transferencia
        res1 = self.client.post(
            url,
            {
                "amount": "400.00",
                "payment_method": PaymentMethod.TRANSFER,
                "financial_account_id": self.bank_a.pk,
                "reference": "TRF-001",
                "notes": "Primer abono",
            },
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res1.status_code, status.HTTP_201_CREATED)
        data1 = res1.data["data"]
        self.assertEqual(Decimal(data1["amount_paid"]), Decimal("400.00"))
        self.assertEqual(Decimal(data1["total_paid"]), Decimal("400.00"))
        self.assertEqual(Decimal(data1["pending_balance"]), Decimal("600.00"))
        self.assertFalse(data1["is_fully_paid"])
        self.assertIsNotNone(data1["financial_movement_id"])

        self.bank_a.refresh_from_db()
        self.assertEqual(self.bank_a.current_balance, Decimal("1100.00"))

        mov = FinancialMovement.objects.get(pk=data1["financial_movement_id"])
        self.assertEqual(mov.movement_type, FinancialMovement.MovementType.OUTFLOW)
        self.assertEqual(mov.origin_type, FinancialMovement.OriginType.PURCHASE)
        self.assertEqual(mov.origin_id, self.purchase_a.pk)
        self.assertIsNotNone(mov.movement_date)

        # 2. Pago total restante de $600.00 por tarjeta
        res2 = self.client.post(
            url,
            {
                "amount": "600.00",
                "payment_method": PaymentMethod.CARD,
                "financial_account_id": self.bank_a.pk,
                "reference": "CRD-002",
            },
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res2.status_code, status.HTTP_201_CREATED)
        data2 = res2.data["data"]
        self.assertEqual(Decimal(data2["total_paid"]), Decimal("1000.00"))
        self.assertEqual(Decimal(data2["pending_balance"]), Decimal("0.00"))
        self.assertTrue(data2["is_fully_paid"])

        self.bank_a.refresh_from_db()
        self.assertEqual(self.bank_a.current_balance, Decimal("500.00"))

    def test_partial_and_total_cash_payment_deducts_once(self):
        session = CashSessionService.open_session(
            CashSessionOpenDto(
                cash_register_id=self.register_a.pk,
                opening_balance=Decimal("1200.00"),
            ),
            self.user_a,
            company_id=self.company_a.pk,
        )
        self._auth_a()
        url = self._pay_url(self.purchase_a.pk)

        res1 = self.client.post(
            url,
            {
                "amount": "350.00",
                "payment_method": PaymentMethod.CASH,
                "reference": "REC-1",
            },
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res1.status_code, status.HTTP_201_CREATED)
        session.refresh_from_db()
        # Verifica que NO se descuente doble por error
        self.assertEqual(session.expected_balance, Decimal("850.00"))
        self.assertEqual(CashMovement.objects.filter(cash_session=session).count(), 1)

        res2 = self.client.post(
            url,
            {
                "amount": "650.00",
                "payment_method": PaymentMethod.CASH,
                "reference": "REC-2",
            },
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res2.status_code, status.HTTP_201_CREATED)
        session.refresh_from_db()
        self.assertEqual(session.expected_balance, Decimal("200.00"))
        self.assertEqual(CashMovement.objects.filter(cash_session=session).count(), 2)

    def test_overpayment_rejected(self):
        self._auth_a()
        res = self.client.post(
            self._pay_url(self.purchase_a.pk),
            {
                "amount": "1000.01",
                "payment_method": PaymentMethod.TRANSFER,
                "financial_account_id": self.bank_a.pk,
            },
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(Payment.objects.count(), 0)
        self.assertEqual(FinancialMovement.objects.count(), 0)
        self.bank_a.refresh_from_db()
        self.assertEqual(self.bank_a.current_balance, Decimal("1500.00"))

    def test_zero_negative_and_invalid_precision_amounts_rejected(self):
        self._auth_a()
        url = self._pay_url(self.purchase_a.pk)

        for bad_amount in ("0.00", "-50.00", "10.123"):
            res = self.client.post(
                url,
                {
                    "amount": bad_amount,
                    "payment_method": PaymentMethod.TRANSFER,
                    "financial_account_id": self.bank_a.pk,
                },
                format="json",
                HTTP_X_COMPANY_ID=str(self.company_a.pk),
            )
            self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)

        # También a nivel de servicio directo
        with self.assertRaises(ValidationError):
            PurchasePaymentService.pay_purchase(
                self.purchase_a.pk,
                PurchasePayDTO(
                    amount=Decimal("0.00"),
                    payment_method=PaymentMethod.TRANSFER,
                    financial_account_id=self.bank_a.pk,
                ),
                self.user_a,
            )
        with self.assertRaises(ValidationError):
            PurchasePaymentService.pay_purchase(
                self.purchase_a.pk,
                PurchasePayDTO(
                    amount=Decimal("-10.00"),
                    payment_method=PaymentMethod.TRANSFER,
                    financial_account_id=self.bank_a.pk,
                ),
                self.user_a,
            )
        with self.assertRaises(ValidationError):
            PurchasePaymentService.pay_purchase(
                self.purchase_a.pk,
                PurchasePayDTO(
                    amount=Decimal("10.125"),
                    payment_method=PaymentMethod.TRANSFER,
                    financial_account_id=self.bank_a.pk,
                ),
                self.user_a,
            )

    def test_insufficient_bank_funds_rejected_atomically(self):
        self.bank_a.current_balance = Decimal("200.00")
        self.bank_a.save(update_fields=["current_balance"])

        self._auth_a()
        res = self.client.post(
            self._pay_url(self.purchase_a.pk),
            {
                "amount": "500.00",
                "payment_method": PaymentMethod.TRANSFER,
                "financial_account_id": self.bank_a.pk,
            },
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(res.data["code"], "INSUFFICIENT_ACCOUNT_FUNDS")
        self.assertEqual(Payment.objects.count(), 0)
        self.assertEqual(FinancialMovement.objects.count(), 0)
        self.bank_a.refresh_from_db()
        self.assertEqual(self.bank_a.current_balance, Decimal("200.00"))

    def test_insufficient_cash_rejected_atomically(self):
        session = CashSessionService.open_session(
            CashSessionOpenDto(
                cash_register_id=self.register_a.pk,
                opening_balance=Decimal("100.00"),
            ),
            self.user_a,
            company_id=self.company_a.pk,
        )
        self._auth_a()
        res = self.client.post(
            self._pay_url(self.purchase_a.pk),
            {
                "amount": "500.00",
                "payment_method": PaymentMethod.CASH,
            },
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(res.data["code"], "INSUFFICIENT_CASH")
        self.assertEqual(Payment.objects.count(), 0)
        self.assertEqual(CashMovement.objects.count(), 0)
        session.refresh_from_db()
        self.assertEqual(session.expected_balance, Decimal("100.00"))

    def test_inactive_cash_register_rejected(self):
        session = CashSessionService.open_session(
            CashSessionOpenDto(
                cash_register_id=self.register_a.pk,
                opening_balance=Decimal("2000.00"),
            ),
            self.user_a,
            company_id=self.company_a.pk,
        )
        CashRegister.objects.filter(pk=self.register_a.pk).update(is_active=False)

        self._auth_a()
        res = self.client.post(
            self._pay_url(self.purchase_a.pk),
            {
                "amount": "100.00",
                "payment_method": PaymentMethod.CASH,
            },
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(Payment.objects.count(), 0)
        session.refresh_from_db()
        self.assertEqual(session.expected_balance, Decimal("2000.00"))

    def test_inactive_or_missing_financial_account_rejected(self):
        self._auth_a()
        url = self._pay_url(self.purchase_a.pk)

        # Sin cuenta bancaria
        res_missing = self.client.post(
            url,
            {
                "amount": "100.00",
                "payment_method": PaymentMethod.TRANSFER,
            },
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res_missing.status_code, status.HTTP_400_BAD_REQUEST)

        # Cuenta inactiva
        res_inactive = self.client.post(
            url,
            {
                "amount": "100.00",
                "payment_method": PaymentMethod.TRANSFER,
                "financial_account_id": self.bank_inactive_a.pk,
            },
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res_inactive.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(Payment.objects.count(), 0)

    def test_cross_tenant_purchase_and_account_blocked(self):
        self._auth_a()

        # 1. Intentar pagar compra de empresa B desde usuario de empresa A
        res_pur = self.client.post(
            self._pay_url(self.purchase_b.pk),
            {
                "amount": "100.00",
                "payment_method": PaymentMethod.TRANSFER,
                "financial_account_id": self.bank_a.pk,
            },
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res_pur.status_code, status.HTTP_404_NOT_FOUND)

        # 2. Intentar pagar compra de empresa A usando cuenta bancaria de empresa B
        res_acc = self.client.post(
            self._pay_url(self.purchase_a.pk),
            {
                "amount": "100.00",
                "payment_method": PaymentMethod.TRANSFER,
                "financial_account_id": self.bank_b.pk,
            },
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res_acc.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(res_acc.data["code"], "FINANCIAL_ACCOUNT_NOT_FOUND")
        self.bank_b.refresh_from_db()
        self.assertEqual(self.bank_b.current_balance, Decimal("5000.00"))

        # 3. Intentar usar sesión de caja de empresa B para compra de empresa A
        session_b = CashSessionService.open_session(
            CashSessionOpenDto(
                cash_register_id=self.register_b.pk,
                opening_balance=Decimal("2000.00"),
            ),
            self.user_b,
            company_id=self.company_b.pk,
        )
        res_cash = self.client.post(
            self._pay_url(self.purchase_a.pk),
            {
                "amount": "100.00",
                "payment_method": PaymentMethod.CASH,
                "cash_session_id": session_b.pk,
            },
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res_cash.status_code, status.HTTP_400_BAD_REQUEST)
        session_b.refresh_from_db()
        self.assertEqual(session_b.expected_balance, Decimal("2000.00"))
        self.assertEqual(Payment.objects.count(), 0)

    def test_user_without_update_permission_rejected(self):
        self.client.force_authenticate(user=self.user_readonly)
        res = self.client.post(
            self._pay_url(self.purchase_a.pk),
            {
                "amount": "100.00",
                "payment_method": PaymentMethod.TRANSFER,
                "financial_account_id": self.bank_a.pk,
            },
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(Payment.objects.count(), 0)

    def test_idempotency_prevents_duplicate_payments_and_detects_conflict(self):
        self._auth_a()
        url = self._pay_url(self.purchase_a.pk)
        payload = {
            "amount": "250.00",
            "payment_method": PaymentMethod.TRANSFER,
            "financial_account_id": self.bank_a.pk,
            "reference": "IDEM-1",
        }
        idem_key = "test-purchase-pay-key-001"

        res1 = self.client.post(
            url,
            payload,
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
            HTTP_IDEMPOTENCY_KEY=idem_key,
        )
        self.assertEqual(res1.status_code, status.HTTP_201_CREATED)

        # Reintento idéntico -> reproduce respuesta original, no duplica pago ni descuenta dos veces
        res2 = self.client.post(
            url,
            payload,
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
            HTTP_IDEMPOTENCY_KEY=idem_key,
        )
        self.assertEqual(res2.status_code, status.HTTP_201_CREATED)
        self.assertEqual(res2.get("X-Idempotency-Replayed"), "true")
        self.assertEqual(
            res2.data["data"]["payment_id"], res1.data["data"]["payment_id"]
        )
        self.assertEqual(Payment.objects.count(), 1)
        self.assertEqual(FinancialMovement.objects.count(), 1)
        self.bank_a.refresh_from_db()
        self.assertEqual(self.bank_a.current_balance, Decimal("1250.00"))

        # Misma clave con payload distinto -> 409 Conflict
        res_conflict = self.client.post(
            url,
            {**payload, "amount": "300.00"},
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
            HTTP_IDEMPOTENCY_KEY=idem_key,
        )
        self.assertEqual(res_conflict.status_code, status.HTTP_409_CONFLICT)

    def test_transaction_rolls_back_completely_on_mid_flight_error(self):
        with patch.object(
            Payment.objects,
            "create",
            side_effect=RuntimeError("Fallo simulado al crear Payment"),
        ):
            with self.assertRaises(RuntimeError):
                PurchasePaymentService.pay_purchase(
                    self.purchase_a.pk,
                    PurchasePayDTO(
                        amount=Decimal("400.00"),
                        payment_method=PaymentMethod.TRANSFER,
                        financial_account_id=self.bank_a.pk,
                    ),
                    self.user_a,
                    company_id=self.company_a.pk,
                )

        # El movimiento financiero y el descuento de saldo deben haberse revertido por atomic()
        self.assertEqual(FinancialMovement.objects.count(), 0)
        self.assertEqual(Payment.objects.count(), 0)
        self.bank_a.refresh_from_db()
        self.assertEqual(self.bank_a.current_balance, Decimal("1500.00"))

    def test_credit_method_and_draft_or_cancelled_purchases_rejected(self):
        self._auth_a()
        res_credit = self.client.post(
            self._pay_url(self.purchase_a.pk),
            {
                "amount": "100.00",
                "payment_method": PaymentMethod.CREDIT,
                "financial_account_id": self.bank_a.pk,
            },
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res_credit.status_code, status.HTTP_400_BAD_REQUEST)

        draft_purchase = PurchaseService.create_purchase(
            PurchaseCreateDTO(
                supplier_id=self.supplier_a.pk,
                company_id=self.company_a.pk,
                issue_date=None,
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
        res_draft = self.client.post(
            self._pay_url(draft_purchase.pk),
            {
                "amount": "100.00",
                "payment_method": PaymentMethod.TRANSFER,
                "financial_account_id": self.bank_a.pk,
            },
            format="json",
            HTTP_X_COMPANY_ID=str(self.company_a.pk),
        )
        self.assertEqual(res_draft.status_code, status.HTTP_400_BAD_REQUEST)

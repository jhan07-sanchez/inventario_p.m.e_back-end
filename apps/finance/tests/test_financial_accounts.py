from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient

from apps.company_info.models import CompanyInfo
from apps.core.exceptions.custom_exceptions import (
    FinancialAccountAlreadyExistsException,
    FinancialAccountNotFoundException,
    InvalidFinancialAmountException,
)
from apps.finance.dto.financial_dto import (
    FinancialAccountCreateDTO,
    FinancialAccountUpdateDTO,
)
from apps.finance.models.financial_account import FinancialAccount
from apps.finance.selectors.financial_account_selector import FinancialAccountSelector
from apps.finance.services.financial_account_service import FinancialAccountService
from apps.subscriptions.models import Plan
from apps.subscriptions.services.subscription_service import SubscriptionService
from apps.users.models import CompanyMembership, Role, User, UserRole


class FinancialAccountTests(TestCase):
    """Tests para el módulo de Cuentas Financieras (Tesorería)."""

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _extract_results(response_data):
        """
        Extrae la lista de resultados de una respuesta API,
        independientemente de si está paginada o no.

        Estructura paginada:  {"data": {"count": N, "results": [...]}}
        Estructura directa:   {"data": [...]}
        """
        data = response_data.get("data", response_data.get("results", []))
        if isinstance(data, dict):
            return data.get("results", [])
        return data if isinstance(data, list) else []

    # ------------------------------------------------------------------
    # setUp
    # ------------------------------------------------------------------
    def setUp(self):
        cache.clear()
        self.client = APIClient()

        self.company = CompanyInfo.objects.create(
            business_name="software Inventario P.M.E.",
            tax_id="900000001-1",
        )
        self.user = User.objects.create_user(
            username="tesorero",
            password="Password123!",
            email="tesorero@example.com",
            document_number="80001001",
        )
        self.role = Role.objects.create(
            role_name="tesoreria_role",
            permissions={
                "finance.view": True,
                "finance.create": True,
                "finance.update": True,
                "finance.delete": True,
            },
        )
        CompanyMembership.objects.create(
            user=self.user,
            company=self.company,
            role=self.role,
            is_active=True,
            status=CompanyMembership.MembershipStatus.ACTIVE,
        )
        UserRole.objects.create(user=self.user, role=self.role)

        # Plan con módulo 'finance' habilitado + suscripción activa
        self.plan = Plan.objects.create(
            code="TEST_FULL",
            name="Plan Test Completo",
            price=Decimal("0.00"),
            billing_cycle=Plan.BillingCycle.MONTHLY,
            max_users=10,
            max_products=1000,
            max_invoices_per_month=1000,
            enabled_modules=["finance", "inventory", "sales"],
            is_active=True,
        )
        SubscriptionService.assign_or_renew_plan(
            self.company, self.plan, duration_days=365
        )

        self.client.force_authenticate(user=self.user)
        self.client.defaults["HTTP_X_COMPANY_ID"] = str(self.company.pk)

    def test_create_account_service_success(self):
        dto = FinancialAccountCreateDTO(
            name="Bancolombia Ahorros",
            account_type=FinancialAccount.AccountType.BANK,
            account_number="123456789",
            bank_name="Bancolombia",
            currency="COP",
            initial_balance=Decimal("5000000.00"),
            description="Cuenta principal operativa",
        )
        account = FinancialAccountService.create_account(dto)

        self.assertIsNotNone(account.pk)
        self.assertEqual(account.name, "Bancolombia Ahorros")
        self.assertEqual(account.current_balance, Decimal("5000000.00"))
        self.assertTrue(account.is_active)

    def test_create_account_negative_initial_balance_raises_error(self):
        dto = FinancialAccountCreateDTO(
            name="Caja Negativa",
            account_type=FinancialAccount.AccountType.CASH,
            initial_balance=Decimal("-100.00"),
        )
        with self.assertRaises(InvalidFinancialAmountException):
            FinancialAccountService.create_account(dto)

    def test_create_duplicate_account_name_raises_error(self):
        dto = FinancialAccountCreateDTO(
            name="Davivienda",
            account_type=FinancialAccount.AccountType.BANK,
            initial_balance=Decimal("1000.00"),
        )
        FinancialAccountService.create_account(dto)

        with self.assertRaises(FinancialAccountAlreadyExistsException):
            FinancialAccountService.create_account(dto)

    def test_update_account_service(self):
        dto = FinancialAccountCreateDTO(
            name="Cuenta Test",
            account_type=FinancialAccount.AccountType.BANK,
            initial_balance=Decimal("1000.00"),
        )
        account = FinancialAccountService.create_account(dto)

        update_dto = FinancialAccountUpdateDTO(
            name="Cuenta Test Modificada",
            bank_name="Banco de Bogotá",
        )
        updated = FinancialAccountService.update_account(account.pk, update_dto)
        self.assertEqual(updated.name, "Cuenta Test Modificada")
        self.assertEqual(updated.bank_name, "Banco de Bogotá")

    def test_update_duplicate_name_raises_error(self):
        FinancialAccountService.create_account(
            FinancialAccountCreateDTO(
                name="Cuenta 1",
                account_type=FinancialAccount.AccountType.BANK,
                initial_balance=Decimal("1000.00"),
            )
        )
        acc2 = FinancialAccountService.create_account(
            FinancialAccountCreateDTO(
                name="Cuenta 2",
                account_type=FinancialAccount.AccountType.BANK,
                initial_balance=Decimal("1000.00"),
            )
        )
        with self.assertRaises(FinancialAccountAlreadyExistsException):
            FinancialAccountService.update_account(
                acc2.pk, FinancialAccountUpdateDTO(name="Cuenta 1")
            )

    def test_deactivate_account_soft_delete(self):
        dto = FinancialAccountCreateDTO(
            name="Caja Menor",
            account_type=FinancialAccount.AccountType.CASH,
            initial_balance=Decimal("500.00"),
        )
        account = FinancialAccountService.create_account(dto)
        FinancialAccountService.deactivate_account(account.pk)

        account.refresh_from_db()
        self.assertFalse(account.is_active)
        self.assertIsNotNone(account.deleted_at)

    def test_deactivate_non_existent_account_raises_error(self):
        with self.assertRaises(FinancialAccountNotFoundException):
            FinancialAccountService.deactivate_account(999999)

    def test_account_endpoints_crud(self):
        # 1. Crear via API
        payload = {
            "name": "Nequi Empresarial",
            "account_type": "DIGITAL_WALLET",
            "account_number": "3001234567",
            "bank_name": "Nequi",
            "initial_balance": "250000.00",
        }
        url = reverse("financial-accounts-list")
        res = self.client.post(url, data=payload, format="json")
        self.assertEqual(res.status_code, status.HTTP_201_CREATED)
        account_id = res.data["data"]["id_financial_account"]

        # 2. Listar
        res_list = self.client.get(url)
        self.assertEqual(res_list.status_code, status.HTTP_200_OK)
        accounts_data = self._extract_results(res_list.data)
        self.assertTrue(len(accounts_data) >= 1)

        # 3. Detalle
        detail_url = reverse("financial-accounts-detail", kwargs={"pk": account_id})
        res_detail = self.client.get(detail_url)
        self.assertEqual(res_detail.status_code, status.HTTP_200_OK)
        self.assertEqual(res_detail.data["data"]["name"], "Nequi Empresarial")

        # 4. Actualizar
        res_update = self.client.put(
            detail_url, data={"name": "Nequi Oficial"}, format="json"
        )
        self.assertEqual(res_update.status_code, status.HTTP_200_OK)
        self.assertEqual(res_update.data["data"]["name"], "Nequi Oficial")

        # 5. Desactivar
        res_delete = self.client.delete(detail_url)
        self.assertEqual(res_delete.status_code, status.HTTP_200_OK)

        # 6. Listar sin include_deleted no debe retornar la cuenta desactivada
        res_list_active = self.client.get(url)
        results_active = self._extract_results(res_list_active.data)
        active_ids = [a["id_financial_account"] for a in results_active]
        self.assertNotIn(account_id, active_ids)

        # 7. Listar con include_deleted=true sí la debe incluir
        res_list_all = self.client.get(f"{url}?include_deleted=true")
        results_all = self._extract_results(res_list_all.data)
        all_ids = [a["id_financial_account"] for a in results_all]
        self.assertIn(account_id, all_ids)

        # 8. Restaurar via API
        restore_url = reverse("financial-accounts-restore", kwargs={"pk": account_id})
        res_restore = self.client.post(restore_url)
        self.assertEqual(res_restore.status_code, status.HTTP_200_OK)
        self.assertTrue(res_restore.data["data"]["is_active"])

    def test_restore_account_service(self):
        dto = FinancialAccountCreateDTO(
            name="Caja Chica Sucursal",
            account_type=FinancialAccount.AccountType.CASH,
            initial_balance=Decimal("200000.00"),
        )
        account = FinancialAccountService.create_account(dto)
        FinancialAccountService.deactivate_account(account.pk)

        account.refresh_from_db()
        self.assertFalse(account.is_active)

        restored = FinancialAccountService.restore_account(account.pk)
        self.assertTrue(restored.is_active)
        self.assertIsNone(restored.deleted_at)

    def test_restore_account_duplicate_name_conflict(self):
        # 1. Crear y desactivar cuenta "Bancolombia Principal"
        acc1 = FinancialAccountService.create_account(
            FinancialAccountCreateDTO(
                name="Bancolombia Principal",
                account_type=FinancialAccount.AccountType.BANK,
                initial_balance=Decimal("1000.00"),
            )
        )
        FinancialAccountService.deactivate_account(acc1.pk)

        # 2. Crear una nueva cuenta activa con el mismo nombre
        FinancialAccountService.create_account(
            FinancialAccountCreateDTO(
                name="Bancolombia Principal",
                account_type=FinancialAccount.AccountType.BANK,
                initial_balance=Decimal("2000.00"),
            )
        )

        # 3. Intentar restaurar la primera debe lanzar conflicto de nombre
        with self.assertRaises(FinancialAccountAlreadyExistsException):
            FinancialAccountService.restore_account(acc1.pk)

    def test_account_unauthorized_access(self):
        unauth_client = APIClient()
        url = reverse("financial-accounts-list")
        res = unauth_client.get(url)
        self.assertEqual(res.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_list_accounts_switch_scenarios_and_legacy_unassigned(self):
        """
        Verifica el ciclo completo del interruptor «Mostrar cuentas inactivas»:
        1. Consulta normal: solo cuentas activas.
        2. Interruptor activado (include_deleted=true): incluye cuentas inactivas (incluyendo legadas company_id=None).
        3. Interruptor desactivado (include_deleted=false): oculta las inactivas.
        4. is_active=false: retorna estrictamente cuentas inactivas.
        """
        # Crear 2 cuentas activas en la empresa
        acc_active_1 = FinancialAccount.objects.create(
            name="Caja Principal Empresa",
            account_type=FinancialAccount.AccountType.CASH,
            company=self.company,
            current_balance=Decimal("100000.00"),
            is_active=True,
        )
        acc_active_2 = FinancialAccount.objects.create(
            name="Banco Operativo Empresa",
            account_type=FinancialAccount.AccountType.BANK,
            company=self.company,
            current_balance=Decimal("500000.00"),
            is_active=True,
        )
        # Crear 1 cuenta inactiva (desactivada/eliminada lógicamente) de la empresa
        acc_inactive = FinancialAccount.objects.create(
            name="Cuenta Ahorros Inactiva",
            account_type=FinancialAccount.AccountType.BANK,
            company=self.company,
            current_balance=Decimal("0.00"),
            is_active=True,
        )
        acc_inactive.soft_delete()

        # Crear 1 cuenta legada inactiva pre-multi-tenant con company_id=None (como Cuenta Prueba)
        acc_legacy = FinancialAccount.objects.create(
            name="Cuenta Legada Sin Empresa",
            account_type=FinancialAccount.AccountType.BANK,
            company=None,
            current_balance=Decimal("0.00"),
            is_active=True,
        )
        acc_legacy.soft_delete()

        url = reverse("financial-accounts-list")

        # 1. Consulta normal (sin query param): solo deben aparecer las activas
        res1 = self.client.get(url)
        self.assertEqual(res1.status_code, status.HTTP_200_OK)
        data1 = self._extract_results(res1.data)
        ids1 = [a["id_financial_account"] for a in data1]
        self.assertIn(acc_active_1.pk, ids1)
        self.assertIn(acc_active_2.pk, ids1)
        self.assertNotIn(acc_inactive.pk, ids1)
        self.assertNotIn(acc_legacy.pk, ids1)

        # 2. Interruptor activado (include_deleted=true): deben aparecer activas e inactivas de la empresa,
        # manteniendo estrictamente aisladas las cuentas huérfanas sin empresa (company=None).
        res2 = self.client.get(f"{url}?include_deleted=true")
        self.assertEqual(res2.status_code, status.HTTP_200_OK)
        data2 = self._extract_results(res2.data)
        ids2 = [a["id_financial_account"] for a in data2]
        self.assertIn(acc_active_1.pk, ids2)
        self.assertIn(acc_active_2.pk, ids2)
        self.assertIn(acc_inactive.pk, ids2)
        self.assertNotIn(acc_legacy.pk, ids2)

        # 3. Interruptor desactivado explícitamente (include_deleted=false)
        res3 = self.client.get(f"{url}?include_deleted=false")
        self.assertEqual(res3.status_code, status.HTTP_200_OK)
        data3 = self._extract_results(res3.data)
        ids3 = [a["id_financial_account"] for a in data3]
        self.assertIn(acc_active_1.pk, ids3)
        self.assertIn(acc_active_2.pk, ids3)
        self.assertNotIn(acc_inactive.pk, ids3)
        self.assertNotIn(acc_legacy.pk, ids3)

        # 4. Filtro directo is_active=false: únicamente cuentas inactivas de la empresa
        res4 = self.client.get(f"{url}?is_active=false")
        self.assertEqual(res4.status_code, status.HTTP_200_OK)
        data4 = self._extract_results(res4.data)
        ids4 = [a["id_financial_account"] for a in data4]
        self.assertNotIn(acc_active_1.pk, ids4)
        self.assertNotIn(acc_active_2.pk, ids4)
        self.assertIn(acc_inactive.pk, ids4)
        self.assertNotIn(acc_legacy.pk, ids4)

    def test_cross_tenant_isolation_protects_other_companies(self):
        """
        Verifica que otra empresa (Company 2) NO tenga visibilidad de cuentas
        de la empresa 1 ni de cuentas legadas no asignadas (company_id=None).
        """
        company_2 = CompanyInfo.objects.create(
            business_name="Segunda Empresa S.A.S.",
            tax_id="900000002-2",
        )
        user_c2 = User.objects.create_user(
            username="tesorero_c2",
            password="Password123!",
            email="tesorero_c2@example.com",
            document_number="80002002",
        )
        CompanyMembership.objects.create(
            user=user_c2,
            company=company_2,
            role=self.role,
            is_active=True,
            status=CompanyMembership.MembershipStatus.ACTIVE,
        )
        UserRole.objects.create(user=user_c2, role=self.role)

        # Suscripción activa para Company 2 (módulo finance habilitado)
        SubscriptionService.assign_or_renew_plan(
            company_2, self.plan, duration_days=365
        )

        # Cuenta de la Empresa 1
        acc_c1 = FinancialAccount.objects.create(
            name="Cuenta Bancaria C1",
            account_type=FinancialAccount.AccountType.BANK,
            company=self.company,
            is_active=True,
        )

        # Cuenta legada sin empresa (pre-multi-tenant)
        acc_legacy = FinancialAccount.objects.create(
            name="Cuenta Legada Huérfana",
            account_type=FinancialAccount.AccountType.BANK,
            company=None,
            is_active=True,
        )
        acc_legacy.soft_delete()

        # Cuenta de C2
        acc_c2 = FinancialAccount.objects.create(
            name="Cuenta Bancaria C2",
            account_type=FinancialAccount.AccountType.BANK,
            company=company_2,
            is_active=True,
        )

        client_c2 = APIClient()
        client_c2.force_authenticate(user=user_c2)
        client_c2.defaults["HTTP_X_COMPANY_ID"] = str(company_2.pk)

        url = reverse("financial-accounts-list")

        # C2 consultando include_deleted=true
        res = client_c2.get(f"{url}?include_deleted=true")
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        data = self._extract_results(res.data)
        ids = [a["id_financial_account"] for a in data]

        # Debe ver su propia cuenta
        self.assertIn(acc_c2.pk, ids)

        # No debe ver cuentas de la Empresa 1 ni cuentas legadas sin empresa
        self.assertNotIn(acc_c1.pk, ids)
        self.assertNotIn(acc_legacy.pk, ids)

    def test_search_and_pagination_on_financial_accounts(self):
        """Verifica que el filtrado por búsqueda y la paginación funcionen con precisión."""
        acc_alpha = FinancialAccount.objects.create(
            name="Daviplata Nómina",
            bank_name="Daviplata",
            account_type=FinancialAccount.AccountType.DIGITAL_WALLET,
            company=self.company,
            is_active=True,
        )
        acc_beta = FinancialAccount.objects.create(
            name="BBVA Recaudo",
            bank_name="BBVA",
            account_type=FinancialAccount.AccountType.BANK,
            company=self.company,
            is_active=True,
        )

        url = reverse("financial-accounts-list")

        # Búsqueda por término específico
        res_search = self.client.get(f"{url}?search=Daviplata")
        self.assertEqual(res_search.status_code, status.HTTP_200_OK)
        data_search = self._extract_results(res_search.data)
        names_search = [a["name"] for a in data_search]
        self.assertIn("Daviplata Nómina", names_search)
        self.assertNotIn("BBVA Recaudo", names_search)

        # Paginación page_size=1
        res_page = self.client.get(f"{url}?page=1&page_size=1")
        self.assertEqual(res_page.status_code, status.HTTP_200_OK)
        results = self._extract_results(res_page.data)
        self.assertEqual(len(results), 1)

    def test_user_without_permissions_is_forbidden(self):
        """Verifica que un usuario sin permiso finance.view sea rechazado (403 Forbidden)."""
        role_no_finance = Role.objects.create(
            role_name="sin_finanzas_role",
            permissions={"sales.view": True},
        )
        user_restricted = User.objects.create_user(
            username="restringido",
            password="Password123!",
            email="restringido@example.com",
            document_number="80003003",
        )
        CompanyMembership.objects.create(
            user=user_restricted,
            company=self.company,
            role=role_no_finance,
            is_active=True,
            status=CompanyMembership.MembershipStatus.ACTIVE,
        )
        UserRole.objects.create(user=user_restricted, role=role_no_finance)

        client_restricted = APIClient()
        client_restricted.force_authenticate(user=user_restricted)
        client_restricted.defaults["HTTP_X_COMPANY_ID"] = str(self.company.pk)

        url = reverse("financial-accounts-list")
        res = client_restricted.get(url)
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)

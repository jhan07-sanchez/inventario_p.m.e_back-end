from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.categories.models.category import Category
from apps.company_info.models import CompanyInfo
from apps.core.exceptions import BusinessException
from apps.core.models.audit_log import AuditLog
from apps.invoices.dto.invoice_dto import InvoiceCreateDTO, InvoiceItemCreateDTO
from apps.invoices.models import Invoice, InvoiceTemplate
from apps.invoices.services.invoice_service import InvoiceService
from apps.products.services.product_service import ProductService
from apps.saas_admin.services.team_service import SaaSTeamService
from apps.sales.models import Sale
from apps.subscriptions.models import Plan, Subscription
from apps.users.models import CompanyMembership, Role
from apps.users.serializers.role_serializer import RoleCreateSerializer
from apps.users.services.user_service import UserService

User = get_user_model()


class SaaSAuthRBACOnboardingQuotasTests(TestCase):
    """
    Suite integral post-remediación del módulo SaaS Admin:
    - Login real de perfiles internos (SUPPORT, SALES, FINANCE, SUPERADMIN) y contexto JWT.
    - Separación estricta de identidades SaaS vs Tenant ERP y Fail-Secure para staff sin rol.
    - Matriz de permisos (Least Privilege) por perfil y endpoint.
    - Protección anti-escalamiento y del último superadministrador.
    - Aprovisionamiento atómico de empresas (Tenants), token único de activación y rollback.
    - Imposición de cuotas comerciales de Plan (max_users, max_products, max_invoices_per_month).
    - Auditoría de eventos de seguridad SaaS sin exposición de secretos.
    """

    def setUp(self):
        cache.clear()
        self.client = APIClient()

        self.superadmin = User.objects.create_superuser(
            username="root_saas",
            email="root@saas.com",
            password="StrongPassword123!",
            document_number="88000001",
            first_name="Root",
            last_name="Admin",
        )

        # Crear miembros del equipo interno mediante el flujo real de SaaSTeamService
        self.support_user = SaaSTeamService.create_member(
            data={
                "username": "soporte_saas",
                "email": "soporte@saas.com",
                "password": "StrongPassword123!",
                "first_name": "Laura",
                "last_name": "Soporte",
                "document_number": "88000002",
                "saas_profile": "SUPPORT",
            },
            actor_user=self.superadmin,
        )
        self.sales_user = SaaSTeamService.create_member(
            data={
                "username": "ventas_saas",
                "email": "ventas@saas.com",
                "password": "StrongPassword123!",
                "first_name": "Carlos",
                "last_name": "Ventas",
                "document_number": "88000003",
                "saas_profile": "SALES",
            },
            actor_user=self.superadmin,
        )
        self.finance_user = SaaSTeamService.create_member(
            data={
                "username": "finanzas_saas",
                "email": "finanzas@saas.com",
                "password": "StrongPassword123!",
                "first_name": "Marta",
                "last_name": "Finanzas",
                "document_number": "88000004",
                "saas_profile": "FINANCE",
            },
            actor_user=self.superadmin,
        )

        # Staff vacío sin rol activo (debe fallar cerrado en IsSaaSAdmin)
        self.empty_staff = User.objects.create_user(
            username="empty_staff",
            email="empty@saas.com",
            password="StrongPassword123!",
            document_number="88000005",
            is_staff=True,
            is_superuser=False,
        )

        # Plan comercial de prueba con límites definidos
        self.plan_starter = Plan.objects.create(
            code="STARTER_TEST",
            name="Plan Starter",
            price="49000.00",
            billing_cycle=Plan.BillingCycle.MONTHLY,
            max_users=2,
            max_products=2,
            max_invoices_per_month=1,
            enabled_modules=["inventory", "products", "sales", "invoices", "users"],
            is_active=True,
        )

        # Empresa A preexistente para pruebas de autorización y cuotas
        self.tenant_owner = User.objects.create_user(
            username="owner_alpha",
            email="owner@alpha.com",
            password="StrongPassword123!",
            document_number="88000010",
            first_name="Owner",
            last_name="Alpha",
        )
        self.company_a = CompanyInfo.objects.create(
            business_name="Empresa Alpha SAS",
            tax_id="900111222-1",
            email="contacto@alpha.com",
            owner_user=self.tenant_owner,
            status=CompanyInfo.CompanyStatus.ACTIVE,
        )
        self.tenant_role = Role.objects.create(
            company=self.company_a,
            role_name="Admin Alpha",
            permissions={"users.view": True, "products.view": True},
            is_active=True,
        )
        CompanyMembership.objects.create(
            user=self.tenant_owner,
            company=self.company_a,
            role=self.tenant_role,
            is_owner=True,
            status=CompanyMembership.MembershipStatus.ACTIVE,
            is_active=True,
        )
        now = timezone.now()
        self.sub_a = Subscription.objects.create(
            company=self.company_a,
            plan=self.plan_starter,
            status=Subscription.Status.TRIAL,
            start_date=now,
            end_date=now + timedelta(days=14),
            is_active=True,
        )

    def _login_api(self, email: str, password: str = "StrongPassword123!"):
        client = APIClient()
        res = client.post(
            "/api/v1/auth/login/",
            {"email": email, "password": password},
            format="json",
        )
        return client, res

    # ──────────────────────────────────────────────────────────────────
    # 1. Flujo real de Login + Security Context + /team/me/
    # ──────────────────────────────────────────────────────────────────

    def test_internal_staff_profiles_login_and_receive_saas_context(self):
        """SUPPORT, SALES y FINANCE inician sesión sin is_superuser y reciben is_staff y permisos saas.*."""
        expected_profiles = [
            ("soporte@saas.com", "SUPPORT", "saas.tenants", "impersonate"),
            ("ventas@saas.com", "SALES", "saas.tenants", "create"),
            ("finanzas@saas.com", "FINANCE", "saas.finance", "view"),
        ]

        for email, expected_prof, expected_mod, expected_act in expected_profiles:
            client, login_res = self._login_api(email)
            self.assertEqual(login_res.status_code, status.HTTP_200_OK, login_res.data)
            payload = login_res.data["data"]
            self.assertTrue(payload["user"]["is_staff"])
            self.assertFalse(payload["user"]["is_superuser"])
            access = payload["access_token"]
            refresh = payload["refresh_token"]

            client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")

            # 1. Endpoint /api/v1/saas-admin/team/me/
            me_res = client.get("/api/v1/saas-admin/team/me/")
            self.assertEqual(me_res.status_code, status.HTTP_200_OK)
            self.assertEqual(me_res.data["data"]["saas_profile"], expected_prof)

            # 2. Endpoint /api/v1/security/context/ con permisos saas.* y sin empresas ERP
            ctx_res = client.get("/api/v1/security/context/")
            self.assertEqual(ctx_res.status_code, status.HTTP_200_OK)
            ctx_data = ctx_res.data["data"]
            self.assertEqual(ctx_data["companies"], [])
            self.assertIsNone(ctx_data["active_company"])
            self.assertTrue(ctx_data["permissions"][expected_mod][expected_act])

            # 3. Cierre de sesión auditable
            out_res = client.post(
                "/api/v1/auth/logout/", {"refresh": refresh}, format="json"
            )
            self.assertEqual(out_res.status_code, status.HTTP_200_OK)

        # Verificar eventos AuditLog sin exposición de contraseña/token
        success_log = AuditLog.objects.filter(
            payload__security_event="SAAS_LOGIN_SUCCESS"
        ).first()
        self.assertIsNotNone(success_log)
        self.assertNotIn("password", str(success_log.payload).lower())
        logout_log = AuditLog.objects.filter(
            payload__security_event="SAAS_LOGOUT"
        ).first()
        self.assertIsNotNone(logout_log)

    def test_failed_saas_login_is_audited_without_password(self):
        _, res = self._login_api("soporte@saas.com", password="WrongPassword999!")
        self.assertEqual(res.status_code, status.HTTP_401_UNAUTHORIZED)
        failed_log = AuditLog.objects.filter(
            payload__security_event="SAAS_LOGIN_FAILED"
        ).first()
        self.assertIsNotNone(failed_log)
        self.assertNotIn("WrongPassword999!", str(failed_log.payload))

    # ──────────────────────────────────────────────────────────────────
    # 2. Separación estricta SaaS vs ERP & Fail-Secure
    # ──────────────────────────────────────────────────────────────────

    def test_identity_separation_and_fail_secure_staff(self):
        # A. Empty is_staff=True without role must be denied everywhere (Fail-Secure)
        empty_client = APIClient()
        empty_client.force_authenticate(user=self.empty_staff)
        self.assertEqual(
            empty_client.get("/api/v1/saas-admin/team/me/").status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            empty_client.get("/api/v1/saas-admin/tenants/").status_code,
            status.HTTP_403_FORBIDDEN,
        )

        # B. Tenant owner cannot access SaaS Admin or forge saas.* in tenant Role
        tenant_client = APIClient()
        tenant_client.force_authenticate(user=self.tenant_owner)
        self.assertEqual(
            tenant_client.get("/api/v1/saas-admin/team/me/").status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            tenant_client.get("/api/v1/saas-admin/tenants/").status_code,
            status.HTTP_403_FORBIDDEN,
        )

        bad_role = RoleCreateSerializer(
            data={
                "role_name": "Evil Role",
                "permissions": {"saas.tenants.view": True},
            }
        )
        self.assertFalse(bad_role.is_valid())

        # C. Pure internal SUPPORT user has ZERO ERP tenant access
        sup_client, login_res = self._login_api("soporte@saas.com")
        token = login_res.data["data"]["access_token"]
        sup_client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {token}",
            HTTP_X_COMPANY_ID=str(self.company_a.id_company),
        )
        self.assertEqual(
            sup_client.get("/api/v1/products/").status_code,
            status.HTTP_403_FORBIDDEN,
        )

    # ──────────────────────────────────────────────────────────────────
    # 3. Matriz RBAC / Least Privilege por perfil SaaS
    # ──────────────────────────────────────────────────────────────────

    def test_rbac_least_privilege_support_sales_finance(self):
        # SUPPORT
        sup = APIClient()
        sup.force_authenticate(user=self.support_user)
        self.assertEqual(sup.get("/api/v1/saas-admin/tenants/").status_code, 200)
        self.assertEqual(
            sup.get("/api/v1/saas-admin/tenants/metrics/").status_code, 200
        )
        self.assertEqual(sup.get("/api/v1/versions/").status_code, 200)
        self.assertEqual(
            sup.post("/api/v1/versions/", {}, format="json").status_code,
            403,
        )
        self.assertEqual(
            sup.post(
                f"/api/v1/saas-admin/tenants/{self.company_a.id_company}/impersonate/",
                {"reason": "Soporte de ticket #101"},
                format="json",
            ).status_code,
            200,
        )
        # Denegados para SUPPORT
        self.assertEqual(
            sup.post("/api/v1/saas-admin/tenants/", {}, format="json").status_code, 403
        )
        self.assertEqual(
            sup.post(
                f"/api/v1/saas-admin/tenants/{self.company_a.id_company}/actions/",
                {"action": "suspend", "reason": "No autorizado"},
                format="json",
            ).status_code,
            403,
        )
        self.assertEqual(sup.get("/api/v1/saas-admin/audit/").status_code, 403)
        self.assertEqual(sup.get("/api/v1/saas-admin/team/").status_code, 403)
        self.assertEqual(
            sup.post("/api/v1/saas-admin/plans/", {}, format="json").status_code, 403
        )

        # SALES
        sales = APIClient()
        sales.force_authenticate(user=self.sales_user)
        self.assertEqual(sales.get("/api/v1/saas-admin/plans/").status_code, 200)
        self.assertEqual(
            sales.post(
                f"/api/v1/saas-admin/tenants/{self.company_a.id_company}/actions/",
                {
                    "action": "extend-trial",
                    "extra_days": 5,
                    "reason": "Cierre comercial",
                },
                format="json",
            ).status_code,
            200,
        )
        # Denegados para SALES
        self.assertEqual(
            sales.post(
                f"/api/v1/saas-admin/tenants/{self.company_a.id_company}/actions/",
                {"action": "suspend", "reason": "No permitido ventas"},
                format="json",
            ).status_code,
            403,
        )
        self.assertEqual(
            sales.post(
                f"/api/v1/saas-admin/tenants/{self.company_a.id_company}/impersonate/",
                {"reason": "No permitido"},
                format="json",
            ).status_code,
            403,
        )
        self.assertEqual(sales.get("/api/v1/saas-admin/audit/").status_code, 403)

        # FINANCE
        fin = APIClient()
        fin.force_authenticate(user=self.finance_user)
        self.assertEqual(
            fin.get("/api/v1/saas-admin/tenants/metrics/").status_code, 200
        )
        self.assertEqual(fin.get("/api/v1/saas-admin/audit/").status_code, 200)
        self.assertEqual(fin.get("/api/v1/saas-admin/subscriptions/").status_code, 200)
        self.assertEqual(
            fin.post(
                f"/api/v1/saas-admin/tenants/{self.company_a.id_company}/actions/",
                {"action": "extend-trial", "extra_days": 3, "reason": "No finanzas"},
                format="json",
            ).status_code,
            403,
        )

    def test_last_active_superuser_cannot_be_deactivated_or_demoted(self):
        """Impide desactivar o degradar al único superadministrador activo."""
        with self.assertRaises(BusinessException):
            SaaSTeamService.update_member(
                user_id=self.superadmin.pk,
                data={"saas_profile": "SUPPORT"},
                actor_user=self.superadmin,
            )

        second_super = SaaSTeamService.create_member(
            data={
                "username": "root_second",
                "email": "root2@saas.com",
                "password": "StrongPassword123!",
                "first_name": "Sec",
                "last_name": "Super",
                "document_number": "88000099",
                "saas_profile": "SUPERADMIN",
            },
            actor_user=self.superadmin,
        )
        # Ahora sí puede desactivar a second_super porque queda self.superadmin
        SaaSTeamService.toggle_status(
            user_id=second_super.pk, is_active=False, actor_user=self.superadmin
        )
        # Intentar desactivar al último restante falla
        with self.assertRaises(BusinessException):
            SaaSTeamService.update_member(
                user_id=self.superadmin.pk,
                data={"is_active": False},
                actor_user=self.superadmin,
            )

    # ──────────────────────────────────────────────────────────────────
    # 4. Aprovisionamiento atómico de Empresas + Activación + Rollback
    # ──────────────────────────────────────────────────────────────────

    def test_atomic_tenant_creation_and_one_time_activation(self):
        client = APIClient()
        client.force_authenticate(user=self.sales_user)

        res = client.post(
            "/api/v1/saas-admin/tenants/",
            {
                "business_name": "Nueva Corporación Beta SAS",
                "trade_name": "Beta ERP",
                "tax_id": "901555666-7",
                "email": "info@beta.com",
                "city": "Bogotá",
                "plan_id": self.plan_starter.id_plan,
                "subscription_status": "TRIAL",
                "duration_days": 14,
                "owner_first_name": "Ana",
                "owner_last_name": "Beta",
                "owner_username": "ana_beta",
                "owner_email": "ana@beta.com",
                "owner_document_number": "10203040",
            },
            format="json",
        )
        self.assertEqual(res.status_code, status.HTTP_201_CREATED, res.data)
        data = res.data["data"]
        cid = data["company"]["id_company"]
        activation = data["owner_activation"]
        self.assertTrue(activation["activation_required"])

        # Verificar propietario aislado, membresía, suscripción y plantillas base
        owner = User.objects.get(email="ana@beta.com")
        self.assertFalse(owner.is_staff)
        self.assertFalse(owner.is_superuser)
        self.assertTrue(
            CompanyMembership.objects.filter(
                user=owner, company_id=cid, is_owner=True, status="ACTIVE"
            ).exists()
        )
        self.assertEqual(InvoiceTemplate.objects.filter(company_id=cid).count(), 3)

        # Activar cuenta con token de un solo uso
        act_res = APIClient().post(
            "/api/v1/auth/activate-account/",
            {
                "uidb64": activation["uidb64"],
                "token": activation["token"],
                "new_password": "BetaOwnerPassword123!",
            },
            format="json",
        )
        self.assertEqual(act_res.status_code, status.HTTP_200_OK)

        # Reutilizar token debe fallar
        reuse_res = APIClient().post(
            "/api/v1/auth/activate-account/",
            {
                "uidb64": activation["uidb64"],
                "token": activation["token"],
                "new_password": "AnotherPassword123!",
            },
            format="json",
        )
        self.assertEqual(reuse_res.status_code, status.HTTP_400_BAD_REQUEST)

        # Login del propietario recién activado funciona en ERP
        _, owner_login = self._login_api("ana@beta.com", "BetaOwnerPassword123!")
        self.assertEqual(owner_login.status_code, status.HTTP_200_OK)

        # Edición y consulta de actividad
        upd_res = client.patch(
            f"/api/v1/saas-admin/tenants/{cid}/",
            {"city": "Medellín"},
            format="json",
        )
        self.assertEqual(upd_res.status_code, status.HTTP_200_OK)
        self.assertEqual(upd_res.data["data"]["city"], "Medellín")

        actv_res = client.get(f"/api/v1/saas-admin/tenants/{cid}/activity/")
        self.assertEqual(actv_res.status_code, status.HTTP_200_OK)
        self.assertGreaterEqual(len(actv_res.data["data"]["logs"]), 2)

    def test_tenant_creation_rollback_on_duplicate(self):
        client = APIClient()
        client.force_authenticate(user=self.superadmin)
        initial_users = User.objects.count()
        initial_companies = CompanyInfo.objects.count()

        res = client.post(
            "/api/v1/saas-admin/tenants/",
            {
                "business_name": "Duplicada SAS",
                "tax_id": self.company_a.tax_id,
                "email": "dup@dup.com",
                "plan_id": self.plan_starter.id_plan,
                "owner_first_name": "Dup",
                "owner_last_name": "User",
                "owner_username": "dup_user_unique",
                "owner_email": "dupuser@dup.com",
                "owner_document_number": "77777777",
            },
            format="json",
        )
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(User.objects.count(), initial_users)
        self.assertEqual(CompanyInfo.objects.count(), initial_companies)

    # ──────────────────────────────────────────────────────────────────
    # 5. Imposición de cuotas comerciales de Plan (Quotas Enforcement)
    # ──────────────────────────────────────────────────────────────────

    def test_plan_quotas_enforced_for_users_products_and_invoices(self):
        # 1. max_users = 2 (company_a ya tiene 1: tenant_owner)
        UserService.create_user(
            self.company_a.id_company,
            {
                "username": "emp_alpha_2",
                "password": "StrongPassword123!",
                "first_name": "Segundo",
                "last_name": "Usuario",
                "email": "emp2@alpha.com",
                "document_number": "88000011",
                "roles": [self.tenant_role.id_role],
            },
        )
        with self.assertRaises(BusinessException) as ctx_u:
            UserService.create_user(
                self.company_a.id_company,
                {
                    "username": "emp_alpha_3",
                    "password": "StrongPassword123!",
                    "first_name": "Tercer",
                    "last_name": "Usuario",
                    "email": "emp3@alpha.com",
                    "document_number": "88000012",
                    "roles": [self.tenant_role.id_role],
                },
            )
        self.assertEqual(ctx_u.exception.get_codes(), "PLAN_QUOTA_EXCEEDED")

        # 2. max_products = 2
        cat = Category.objects.create(
            company=self.company_a, name="General", is_active=True
        )
        p1 = ProductService.create_product(
            {
                "company": self.company_a,
                "code": "PROD-001",
                "name": "Producto Uno",
                "category": cat,
                "purchase_price": Decimal("1000.00"),
                "sale_price": Decimal("1500.00"),
            }
        )
        ProductService.create_product(
            {
                "company": self.company_a,
                "code": "PROD-002",
                "name": "Producto Dos",
                "category": cat,
                "purchase_price": Decimal("2000.00"),
                "sale_price": Decimal("3000.00"),
            }
        )
        with self.assertRaises(BusinessException) as ctx_p:
            ProductService.create_product(
                {
                    "company": self.company_a,
                    "code": "PROD-003",
                    "name": "Producto Tres",
                    "category": cat,
                    "purchase_price": Decimal("3000.00"),
                    "sale_price": Decimal("4000.00"),
                }
            )
        self.assertEqual(ctx_p.exception.get_codes(), "PLAN_QUOTA_EXCEEDED")

        # 3. max_invoices_per_month = 1
        sale = Sale.objects.create(
            company=self.company_a,
            sale_number="VEN-0001",
            user=self.tenant_owner,
            subtotal=Decimal("1500.00"),
            total=Decimal("1500.00"),
        )
        tpl = InvoiceTemplate.objects.create(
            company=self.company_a,
            name="Factura Base",
            document_type=InvoiceTemplate.DocumentType.SALE_INVOICE,
            is_default=True,
            is_active=True,
        )
        item_dto = InvoiceItemCreateDTO(
            product_id=p1.id_product,
            quantity=Decimal("1"),
            unit_price=Decimal("1500.00"),
        )
        InvoiceService.create_invoice(
            InvoiceCreateDTO(
                invoice_number="FAC-0001",
                document_type=Invoice.DocumentType.SALE_INVOICE,
                template_id=tpl.pk,
                sale_id=sale.pk,
                items=[item_dto],
                company_id=self.company_a.id_company,
            ),
            company_id=self.company_a.id_company,
        )
        with self.assertRaises(BusinessException) as ctx_i:
            InvoiceService.create_invoice(
                InvoiceCreateDTO(
                    invoice_number="FAC-0002",
                    document_type=Invoice.DocumentType.SALE_INVOICE,
                    template_id=tpl.pk,
                    sale_id=sale.pk,
                    items=[item_dto],
                    company_id=self.company_a.id_company,
                ),
                company_id=self.company_a.id_company,
            )
        self.assertEqual(ctx_i.exception.get_codes(), "PLAN_QUOTA_EXCEEDED")

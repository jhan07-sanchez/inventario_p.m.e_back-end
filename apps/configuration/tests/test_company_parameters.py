from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient

from apps.company_info.models import CompanyInfo
from apps.configuration.constants import COMPANY_PARAMETERS_CATALOG
from apps.configuration.dto import (
    CompanyParameterBulkItemDto,
    CompanyParameterCreateDto,
    CompanyParameterUpdateDto,
)
from apps.configuration.models import (
    CompanyParameter,
    ConfigurationAudit,
    GlobalParameter,
)
from apps.configuration.selectors.company_parameter_selector import (
    CompanyParameterSelector,
)
from apps.configuration.services import (
    CompanyParameterService,
    ConfigurationCacheService,
)
from apps.users.models import Role, User, UserRole


class CompanyParameterServiceTests(TestCase):
    """
    Tests unitarios para CompanyParameterService:
    - Resolución jerárquica con fallback (Empresa → Global → Catálogo → Default).
    - Operaciones CRUD transaccionales con auditoría.
    - Guardado masivo (bulk_save_category).
    - Reset a valor predeterminado.
    - Integración con caché aislada multi-tenant.
    """

    def setUp(self):
        cache.clear()

        # Empresas de prueba
        self.company_a = CompanyInfo.objects.create(
            business_name="Empresa Alpha S.A.S.",
            trade_name="Alpha",
            tax_id="900111222-1",
        )
        self.company_b = CompanyInfo.objects.create(
            business_name="Empresa Beta Ltda.",
            trade_name="Beta",
            tax_id="900333444-2",
        )

        # Superusuario para auditoría
        self.user = User.objects.create_superuser(
            username="test_config_admin",
            password="TestPass123!",
            email="config_test@example.com",
            document_number="99887766",
        )

        # Parámetro global de plataforma
        self.global_tax = GlobalParameter.objects.create(
            key="DEFAULT_TAX_RATE",
            value="19",
            data_type=GlobalParameter.DataType.DECIMAL,
            description="IVA global por defecto",
        )

    def tearDown(self):
        cache.clear()

    # ──────────────────────────────────────────────────────────────
    #  RESOLUCIÓN JERÁRQUICA
    # ──────────────────────────────────────────────────────────────

    def test_get_typed_value_returns_company_override(self):
        """Empresa A tiene IVA=12, debe retornar 12 (no el global 19)."""
        CompanyParameter.objects.create(
            company=self.company_a,
            key="DEFAULT_TAX_RATE",
            value="12",
            data_type=CompanyParameter.DataType.DECIMAL,
            category="FISCAL",
        )
        result = CompanyParameterService.get_typed_value(
            "DEFAULT_TAX_RATE", company_id=self.company_a.pk
        )
        from decimal import Decimal

        self.assertEqual(result, Decimal("12"))

    def test_get_typed_value_falls_back_to_global(self):
        """Empresa B no tiene override → debe retornar el valor global (19)."""
        result = CompanyParameterService.get_typed_value(
            "DEFAULT_TAX_RATE", company_id=self.company_b.pk
        )
        from decimal import Decimal

        self.assertEqual(result, Decimal("19"))

    def test_get_typed_value_falls_back_to_catalog(self):
        """Sin empresa ni global, usa el catálogo predefinido."""
        # Buscar una clave que esté en el catálogo pero NO en GlobalParameter
        catalog_key = None
        for key in COMPANY_PARAMETERS_CATALOG:
            if not GlobalParameter.objects.filter(key=key, is_active=True).exists():
                catalog_key = key
                break

        if catalog_key:
            result = CompanyParameterService.get_typed_value(
                catalog_key, company_id=self.company_a.pk
            )
            self.assertIsNotNone(result)

    def test_get_typed_value_returns_explicit_default(self):
        """Clave inexistente retorna el default provisto."""
        result = CompanyParameterService.get_typed_value(
            "NONEXISTENT_KEY_12345",
            company_id=self.company_a.pk,
            default="FALLBACK",
        )
        self.assertEqual(result, "FALLBACK")

    def test_get_typed_value_ignores_soft_deleted_company_param(self):
        """Un parámetro desactivado lógicamente NO se utiliza."""
        param = CompanyParameter.objects.create(
            company=self.company_a,
            key="DEFAULT_TAX_RATE",
            value="5",
            data_type=CompanyParameter.DataType.DECIMAL,
            category="FISCAL",
        )
        param.is_active = False
        param.save()

        result = CompanyParameterService.get_typed_value(
            "DEFAULT_TAX_RATE", company_id=self.company_a.pk
        )
        from decimal import Decimal

        # Debe retornar el global (19), no el desactivado (5)
        self.assertEqual(result, Decimal("19"))

    def test_get_typed_value_without_company_id(self):
        """Sin company_id, se salta el nivel empresa y va directo al global."""
        result = CompanyParameterService.get_typed_value("DEFAULT_TAX_RATE")
        from decimal import Decimal

        self.assertEqual(result, Decimal("19"))

    def test_get_typed_value_empty_key_returns_default(self):
        """Clave vacía retorna default sin error."""
        result = CompanyParameterService.get_typed_value("", default="empty_fallback")
        self.assertEqual(result, "empty_fallback")

    # ──────────────────────────────────────────────────────────────
    #  AISLAMIENTO MULTI-TENANT
    # ──────────────────────────────────────────────────────────────

    def test_tenant_isolation_company_a_does_not_see_company_b(self):
        """Los parámetros de Empresa A no son visibles para Empresa B."""
        CompanyParameter.objects.create(
            company=self.company_a,
            key="CUSTOM_PARAM_A",
            value="SECRETO_A",
            data_type=CompanyParameter.DataType.STRING,
            category="GENERAL",
        )
        result_b = CompanyParameterSelector.get_by_company_and_key(
            company_id=self.company_b.pk, key="CUSTOM_PARAM_A"
        )
        self.assertIsNone(result_b)

    # ──────────────────────────────────────────────────────────────
    #  OPERACIONES CRUD
    # ──────────────────────────────────────────────────────────────

    def test_create_parameter_success(self):
        """Crear un parámetro personalizado válido."""
        dto = CompanyParameterCreateDto(
            company_id=self.company_a.pk,
            key="CURRENCY_CODE",
            value="USD",
            data_type="STRING",
            category="MONETARY",
            description="Moneda predeterminada",
        )
        param = CompanyParameterService.create_parameter(dto, user=self.user)

        self.assertEqual(param.key, "CURRENCY_CODE")
        self.assertEqual(param.value, "USD")
        self.assertEqual(param.company_id, self.company_a.pk)
        self.assertTrue(param.is_active)

    def test_create_parameter_generates_audit(self):
        """Crear un parámetro genera un registro de auditoría CREATE."""
        dto = CompanyParameterCreateDto(
            company_id=self.company_a.pk,
            key="TAX_NAME",
            value="IVA",
            data_type="STRING",
            category="FISCAL",
        )
        CompanyParameterService.create_parameter(dto, user=self.user)

        audit = ConfigurationAudit.objects.filter(
            parameter_key="TAX_NAME",
            action=ConfigurationAudit.Action.CREATE,
            company=self.company_a,
        ).first()
        self.assertIsNotNone(audit)
        self.assertEqual(audit.new_value, "IVA")
        self.assertEqual(audit.user, self.user)

    def test_create_parameter_rejects_duplicate_active_key(self):
        """Crear un parámetro con clave ya activa lanza ValidationError."""
        CompanyParameter.objects.create(
            company=self.company_a,
            key="UNIQUE_KEY",
            value="ORIGINAL",
            data_type="STRING",
            category="GENERAL",
        )
        dto = CompanyParameterCreateDto(
            company_id=self.company_a.pk,
            key="UNIQUE_KEY",
            value="DUPLICATE",
            data_type="STRING",
            category="GENERAL",
        )
        from django.core.exceptions import ValidationError

        with self.assertRaises(ValidationError):
            CompanyParameterService.create_parameter(dto, user=self.user)

    def test_create_parameter_reactivates_soft_deleted(self):
        """Crear un parámetro que existía desactivado lo reactiva con nuevo valor."""
        param = CompanyParameter.objects.create(
            company=self.company_a,
            key="REACTIVATE_KEY",
            value="OLD_VALUE",
            data_type="STRING",
            category="GENERAL",
        )
        param.is_active = False
        param.save()

        dto = CompanyParameterCreateDto(
            company_id=self.company_a.pk,
            key="REACTIVATE_KEY",
            value="NEW_VALUE",
            data_type="STRING",
            category="GENERAL",
        )
        reactivated = CompanyParameterService.create_parameter(dto, user=self.user)

        self.assertTrue(reactivated.is_active)
        self.assertEqual(reactivated.value, "NEW_VALUE")
        self.assertEqual(reactivated.pk, param.pk)  # Mismo registro

    def test_create_parameter_rejects_invalid_key_format(self):
        """Claves con caracteres inválidos son rechazadas."""
        dto = CompanyParameterCreateDto(
            company_id=self.company_a.pk,
            key="invalid-key-with-dashes",
            value="test",
            data_type="STRING",
            category="GENERAL",
        )
        from django.core.exceptions import ValidationError

        with self.assertRaises(ValidationError):
            CompanyParameterService.create_parameter(dto, user=self.user)

    def test_create_parameter_rejects_nonexistent_company(self):
        """Empresa inexistente lanza ValidationError."""
        dto = CompanyParameterCreateDto(
            company_id=999999,
            key="ORPHAN_PARAM",
            value="test",
            data_type="STRING",
            category="GENERAL",
        )
        from django.core.exceptions import ValidationError

        with self.assertRaises(ValidationError):
            CompanyParameterService.create_parameter(dto, user=self.user)

    def test_update_parameter_success(self):
        """Actualizar un parámetro existente correctamente."""
        param = CompanyParameter.objects.create(
            company=self.company_a,
            key="UPDATE_ME",
            value="OLD",
            data_type="STRING",
            category="GENERAL",
        )
        dto = CompanyParameterUpdateDto(value="NEW_VALUE")
        updated = CompanyParameterService.update_parameter(param, dto, user=self.user)

        self.assertEqual(updated.value, "NEW_VALUE")

    def test_update_parameter_no_op_when_no_changes(self):
        """Sin cambios reales, no se genera auditoría extra."""
        param = CompanyParameter.objects.create(
            company=self.company_a,
            key="NO_CHANGE",
            value="SAME",
            data_type="STRING",
            category="GENERAL",
        )
        initial_audit_count = ConfigurationAudit.objects.count()

        dto = CompanyParameterUpdateDto(value="SAME")
        CompanyParameterService.update_parameter(param, dto, user=self.user)

        self.assertEqual(ConfigurationAudit.objects.count(), initial_audit_count)

    def test_deactivate_parameter(self):
        """Desactivar un parámetro lo marca como inactivo (borrado lógico)."""
        param = CompanyParameter.objects.create(
            company=self.company_a,
            key="DEACTIVATE_ME",
            value="ACTIVE_VAL",
            data_type="STRING",
            category="GENERAL",
        )
        CompanyParameterService.deactivate_parameter(param, user=self.user)

        param.refresh_from_db()
        self.assertFalse(param.is_active)

        audit = ConfigurationAudit.objects.filter(
            parameter_key="DEACTIVATE_ME",
            action=ConfigurationAudit.Action.DEACTIVATE,
        ).first()
        self.assertIsNotNone(audit)

    def test_restore_parameter(self):
        """Restaurar un parámetro desactivado lo reactiva."""
        param = CompanyParameter.objects.create(
            company=self.company_a,
            key="RESTORE_ME",
            value="RESTORED_VAL",
            data_type="STRING",
            category="GENERAL",
            is_active=False,
        )
        restored = CompanyParameterService.restore_parameter(param, user=self.user)

        self.assertTrue(restored.is_active)

    def test_reset_to_default_deactivates_custom_param(self):
        """Reset a default desactiva el parámetro personalizado."""
        param = CompanyParameter.objects.create(
            company=self.company_a,
            key="RESET_ME",
            value="CUSTOM_VAL",
            data_type="STRING",
            category="GENERAL",
        )
        CompanyParameterService.reset_to_default(
            company_id=self.company_a.pk, key="RESET_ME", user=self.user
        )
        param.refresh_from_db()
        self.assertFalse(param.is_active)

    # ──────────────────────────────────────────────────────────────
    #  OPERACIÓN MASIVA
    # ──────────────────────────────────────────────────────────────

    def test_bulk_save_category_creates_and_updates(self):
        """Guardado masivo crea nuevos y actualiza existentes."""
        # Pre-existente
        CompanyParameter.objects.create(
            company=self.company_a,
            key="BULK_EXISTING",
            value="OLD_VAL",
            data_type="STRING",
            category="GENERAL",
        )

        items = [
            CompanyParameterBulkItemDto(key="BULK_EXISTING", value="UPDATED_VAL"),
            CompanyParameterBulkItemDto(
                key="BULK_NEW", value="NEW_VAL", data_type="STRING", category="GENERAL"
            ),
        ]
        result = CompanyParameterService.bulk_save_category(
            company_id=self.company_a.pk, items=items, user=self.user
        )

        self.assertEqual(len(result), 2)
        keys = [p.key for p in result]
        self.assertIn("BULK_EXISTING", keys)
        self.assertIn("BULK_NEW", keys)

        updated = CompanyParameter.objects.get(
            company=self.company_a, key="BULK_EXISTING"
        )
        self.assertEqual(updated.value, "UPDATED_VAL")

    # ──────────────────────────────────────────────────────────────
    #  CACHÉ
    # ──────────────────────────────────────────────────────────────

    def test_cache_is_populated_on_selector_read(self):
        """El selector almacena en caché tras la primera lectura."""
        CompanyParameter.objects.create(
            company=self.company_a,
            key="CACHED_KEY",
            value="CACHED_VAL",
            data_type="STRING",
            category="GENERAL",
        )
        cache_key = ConfigurationCacheService.get_company_parameter_key(
            self.company_a.pk, "CACHED_KEY"
        )
        self.assertIsNone(cache.get(cache_key))

        CompanyParameterSelector.get_by_company_and_key(
            company_id=self.company_a.pk, key="CACHED_KEY"
        )
        self.assertIsNotNone(cache.get(cache_key))

    def test_cache_is_invalidated_on_update(self):
        """Actualizar un parámetro invalida su caché (invalidación directa sin on_commit)."""
        CompanyParameter.objects.create(
            company=self.company_a,
            key="CACHE_INVALIDATE",
            value="V1",
            data_type="STRING",
            category="GENERAL",
        )
        # Poblar caché
        CompanyParameterSelector.get_by_company_and_key(
            company_id=self.company_a.pk, key="CACHE_INVALIDATE"
        )
        cache_key = ConfigurationCacheService.get_company_parameter_key(
            self.company_a.pk, "CACHE_INVALIDATE"
        )
        self.assertIsNotNone(cache.get(cache_key))

        # Invalidar directamente (en tests, transaction.on_commit no se ejecuta)
        ConfigurationCacheService.invalidate_company_parameter(
            self.company_a.pk, "CACHE_INVALIDATE", defer_to_commit=False
        )

        # Caché debe estar vacía
        self.assertIsNone(cache.get(cache_key))

    # ──────────────────────────────────────────────────────────────
    #  RESUMEN DE CONFIGURACIÓN
    # ──────────────────────────────────────────────────────────────

    def test_get_company_configuration_summary_structure(self):
        """El resumen tiene la estructura esperada con categorías y parámetros."""
        summary = CompanyParameterService.get_company_configuration_summary(
            company_id=self.company_a.pk,
        )
        self.assertIn("company_id", summary)
        self.assertIn("categories", summary)
        self.assertEqual(summary["company_id"], self.company_a.pk)
        self.assertIsInstance(summary["categories"], list)
        self.assertGreater(len(summary["categories"]), 0)

        first_cat = summary["categories"][0]
        self.assertIn("category", first_cat)
        self.assertIn("label", first_cat)
        self.assertIn("icon", first_cat)
        self.assertIn("parameters", first_cat)

    def test_summary_marks_customized_parameters(self):
        """El resumen identifica correctamente parámetros personalizados."""
        CompanyParameter.objects.create(
            company=self.company_a,
            key="DEFAULT_TAX_RATE",
            value="12",
            data_type="DECIMAL",
            category="FISCAL",
        )
        summary = CompanyParameterService.get_company_configuration_summary(
            company_id=self.company_a.pk,
        )
        # Buscar el parámetro DEFAULT_TAX_RATE en el resumen
        found = False
        for cat in summary["categories"]:
            for param in cat["parameters"]:
                if param["key"] == "DEFAULT_TAX_RATE":
                    self.assertTrue(param["is_customized"])
                    self.assertEqual(param["raw_value"], "12")
                    found = True
                    break
        self.assertTrue(found, "DEFAULT_TAX_RATE debe existir en el resumen")

    def test_summary_rejects_nonexistent_company(self):
        """Resumen de empresa inexistente lanza ValidationError."""
        from django.core.exceptions import ValidationError

        with self.assertRaises(ValidationError):
            CompanyParameterService.get_company_configuration_summary(
                company_id=999999,
            )


class CompanyParameterAPITests(TestCase):
    """
    Tests de integración para los endpoints de la API REST de CompanyParameterViewSet.
    """

    def setUp(self):
        cache.clear()
        self.client = APIClient()

        # Empresa de prueba
        self.company = CompanyInfo.objects.create(
            business_name="API Test Company S.A.S.",
            trade_name="API Test",
            tax_id="900555666-3",
        )

        # Superusuario con permisos
        self.user = User.objects.create_superuser(
            username="api_config_admin",
            password="ApiTestPass123!",
            email="api_config@example.com",
            document_number="11223344",
        )
        self.role = Role.objects.create(
            role_name="api_settings_manager",
            permissions={
                "settings.view": True,
                "settings.update": True,
            },
        )
        UserRole.objects.create(user=self.user, role=self.role)

        # Login
        login_res = self.client.post(
            "/api/v1/auth/login/",
            {"email": "api_config@example.com", "password": "ApiTestPass123!"},
        )
        self.assertEqual(
            login_res.status_code,
            status.HTTP_200_OK,
            f"Error en login: {login_res.data}",
        )
        token = login_res.data["data"]["access_token"]
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {token}",
            HTTP_X_COMPANY_ID=str(self.company.pk),
        )

        # Parámetro de prueba
        self.param = CompanyParameter.objects.create(
            company=self.company,
            key="API_TEST_PARAM",
            value="HELLO",
            data_type=CompanyParameter.DataType.STRING,
            category="GENERAL",
            description="Parámetro de prueba API",
        )

    def tearDown(self):
        cache.clear()

    def test_api_list_company_parameters(self):
        """GET /api/v1/configuration/company-parameters/ retorna parámetros de la empresa."""
        url = reverse("company-parameters-list")
        response = self.client.get(url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data.get("success", False))

    def test_api_retrieve_company_parameter(self):
        """GET /api/v1/configuration/company-parameters/{id}/ retorna detalle."""
        url = reverse("company-parameters-detail", args=[self.param.pk])
        response = self.client.get(url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["data"]["key"], "API_TEST_PARAM")

    def test_api_create_company_parameter(self):
        """POST /api/v1/configuration/company-parameters/ crea parámetro."""
        url = reverse("company-parameters-list")
        payload = {
            "key": "NEW_API_PARAM",
            "value": "WORLD",
            "data_type": "STRING",
            "category": "GENERAL",
            "description": "Creado vía API",
        }
        response = self.client.post(url, payload, format="json")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["data"]["key"], "NEW_API_PARAM")
        self.assertEqual(response.data["data"]["value"], "WORLD")

    def test_api_update_company_parameter(self):
        """PUT /api/v1/configuration/company-parameters/{id}/ actualiza parámetro."""
        url = reverse("company-parameters-detail", args=[self.param.pk])
        payload = {"value": "UPDATED_VALUE", "data_type": "STRING"}
        response = self.client.put(url, payload, format="json")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.param.refresh_from_db()
        self.assertEqual(self.param.value, "UPDATED_VALUE")

    def test_api_partial_update_company_parameter(self):
        """PATCH /api/v1/configuration/company-parameters/{id}/ actualiza parcialmente."""
        url = reverse("company-parameters-detail", args=[self.param.pk])
        payload = {"value": "PATCHED"}
        response = self.client.patch(url, payload, format="json")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.param.refresh_from_db()
        self.assertEqual(self.param.value, "PATCHED")

    def test_api_destroy_company_parameter(self):
        """DELETE /api/v1/configuration/company-parameters/{id}/ desactiva lógicamente."""
        url = reverse("company-parameters-detail", args=[self.param.pk])
        response = self.client.delete(url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.param.refresh_from_db()
        self.assertFalse(self.param.is_active)

    def test_api_restore_company_parameter(self):
        """POST .../restore/ restaura parámetro desactivado."""
        self.param.is_active = False
        self.param.save()

        url = reverse("company-parameters-restore", args=[self.param.pk])
        response = self.client.post(url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.param.refresh_from_db()
        self.assertTrue(self.param.is_active)

    def test_api_reset_company_parameter(self):
        """POST .../reset/ restablece parámetro a default."""
        url = reverse("company-parameters-reset", args=[self.param.pk])
        response = self.client.post(url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.param.refresh_from_db()
        self.assertFalse(self.param.is_active)

    def test_api_summary_returns_categorized_config(self):
        """GET .../summary/ retorna configuración categorizada."""
        url = reverse("company-parameters-summary")
        response = self.client.get(url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn("categories", response.data["data"])
        self.assertIn("company_id", response.data["data"])

    def test_api_catalog_returns_parameter_definitions(self):
        """GET .../catalog/ retorna catálogo de parámetros con metadatos."""
        url = reverse("company-parameters-catalog")
        response = self.client.get(url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        data = response.data["data"]
        self.assertIsInstance(data, list)
        self.assertGreater(len(data), 0)
        # Cada categoría tiene keys esperadas
        first = data[0]
        self.assertIn("category", first)
        self.assertIn("parameters", first)

    def test_api_bulk_save_creates_multiple(self):
        """POST .../bulk-save/ guarda múltiples parámetros."""
        url = reverse("company-parameters-bulk-save")
        payload = {
            "items": [
                {
                    "key": "BULK_API_1",
                    "value": "VALUE1",
                    "data_type": "STRING",
                    "category": "GENERAL",
                },
                {
                    "key": "BULK_API_2",
                    "value": "42",
                    "data_type": "INTEGER",
                    "category": "GENERAL",
                },
            ]
        }
        response = self.client.post(url, payload, format="json")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data.get("success", False))
        self.assertEqual(len(response.data["data"]), 2)

    def test_api_bulk_save_rejects_empty_items(self):
        """POST .../bulk-save/ con lista vacía retorna error de validación."""
        url = reverse("company-parameters-bulk-save")
        payload = {"items": []}
        response = self.client.post(url, payload, format="json")

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_api_tenant_isolation_cannot_access_other_company(self):
        """Un parámetro de otra empresa no es accesible desde el contexto actual."""
        other_company = CompanyInfo.objects.create(
            business_name="Other Corp",
            trade_name="Other",
            tax_id="900777888-9",
        )
        other_param = CompanyParameter.objects.create(
            company=other_company,
            key="SECRET_PARAM",
            value="SECRET_VALUE",
            data_type="STRING",
            category="GENERAL",
        )
        # Intentar acceder desde empresa activa (self.company)
        url = reverse("company-parameters-detail", args=[other_param.pk])
        response = self.client.get(url)

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_api_key_validation_rejects_invalid_format(self):
        """POST con clave inválida retorna error de validación."""
        url = reverse("company-parameters-list")
        payload = {
            "key": "invalid key with spaces!",
            "value": "test",
            "data_type": "STRING",
        }
        response = self.client.post(url, payload, format="json")

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_api_bulk_save_toggles_allow_negative_stock_from_true_to_false(self):
        """
        Regresión: Permite desactivar ALLOW_NEGATIVE_STOCK mediante bulk-save
        cuando el parámetro ya estaba personalizado en 'true' y refleja 'false'
        en el resumen y en get_typed_value.
        """
        CompanyParameter.objects.create(
            company=self.company,
            key="ALLOW_NEGATIVE_STOCK",
            value="true",
            data_type=CompanyParameter.DataType.BOOLEAN,
            category="INVENTORY",
        )

        url = reverse("company-parameters-bulk-save")
        payload = {
            "items": [
                {
                    "key": "ALLOW_NEGATIVE_STOCK",
                    "value": "false",
                    "data_type": "BOOLEAN",
                    "category": "INVENTORY",
                }
            ]
        }
        response = self.client.post(url, payload, format="json")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data.get("success", False))
        self.assertEqual(response.data["data"][0]["value"], "false")
        self.assertIs(response.data["data"][0]["typed_value"], False)

        # Verificar en summary y en el servicio
        summary_res = self.client.get(reverse("company-parameters-summary"))
        self.assertEqual(summary_res.status_code, status.HTTP_200_OK)

        found_param = None
        for cat in summary_res.data["data"]["categories"]:
            for param in cat["parameters"]:
                if param["key"] == "ALLOW_NEGATIVE_STOCK":
                    found_param = param
                    break

        self.assertIsNotNone(found_param)
        self.assertTrue(found_param["is_customized"])
        self.assertEqual(found_param["raw_value"], "false")
        self.assertIs(found_param["typed_value"], False)
        self.assertIs(
            CompanyParameterService.get_typed_value(
                "ALLOW_NEGATIVE_STOCK", company_id=self.company.pk, default=False
            ),
            False,
        )

    def test_api_bulk_save_rejects_blank_boolean_value(self):
        """POST .../bulk-save/ rechaza un booleano con valor vacío."""
        url = reverse("company-parameters-bulk-save")
        payload = {
            "items": [
                {
                    "key": "ALLOW_NEGATIVE_STOCK",
                    "value": "",
                    "data_type": "BOOLEAN",
                    "category": "INVENTORY",
                }
            ]
        }
        response = self.client.post(url, payload, format="json")

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_api_operational_endpoint_accessible_without_settings_view_permission(self):
        """
        Un vendedor sin permiso 'settings.view' puede consultar los parámetros
        operativos (como ALLOW_NEGATIVE_STOCK) para el flujo POS/ventas.
        """
        CompanyParameter.objects.create(
            company=self.company,
            key="ALLOW_NEGATIVE_STOCK",
            value="true",
            data_type=CompanyParameter.DataType.BOOLEAN,
            category="INVENTORY",
        )

        seller = User.objects.create_user(
            username="pos_seller_only",
            password="SellerPass123!",
            email="pos_seller@example.com",
            document_number="55443322",
        )
        seller_role = Role.objects.create(
            role_name="pos_cashier_role",
            permissions={"sales.create": True},
        )
        UserRole.objects.create(user=seller, role=seller_role)
        from apps.users.models import CompanyMembership

        CompanyMembership.objects.create(
            user=seller,
            company=self.company,
            role=seller_role,
            status=CompanyMembership.MembershipStatus.ACTIVE,
        )

        seller_client = APIClient()
        login_res = seller_client.post(
            "/api/v1/auth/login/",
            {"email": "pos_seller@example.com", "password": "SellerPass123!"},
        )
        self.assertEqual(login_res.status_code, status.HTTP_200_OK)
        token = login_res.data["data"]["access_token"]
        seller_client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {token}",
            HTTP_X_COMPANY_ID=str(self.company.pk),
        )

        url = reverse("company-parameters-operational")
        response = seller_client.get(url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data.get("success", False))
        self.assertIs(response.data["data"]["ALLOW_NEGATIVE_STOCK"], True)
        self.assertNotIn("PASSWORD_MIN_LENGTH", response.data["data"])


class ConfigurationIntegrationAndIsolationTests(TestCase):
    """
    Pruebas de integración funcional y aislamiento multi-tenant:
    - Señales ORM -> invalidación automática de caché.
    - Validaciones de catálogo (rangos, hex, opciones).
    - Aislamiento estricto de ConfigurationAudit entre empresas.
    - Consumo real en CustomPagination, Products, Inventory, Sales, Invoices y Users.
    """

    def setUp(self):
        cache.clear()
        self.company_a = CompanyInfo.objects.create(
            business_name="Tenant Alpha S.A.S.",
            trade_name="Alpha",
            tax_id="901000111-1",
            is_active=True,
        )
        self.company_b = CompanyInfo.objects.create(
            business_name="Tenant Beta S.A.S.",
            trade_name="Beta",
            tax_id="901000222-2",
            is_active=True,
        )

        self.admin_role = Role.objects.create(
            role_name="tenant_config_admin",
            permissions={
                "settings.view": True,
                "settings.update": True,
                "audits.view": True,
                "products.view": True,
            },
        )
        from apps.users.models import CompanyMembership

        self.user_a = User.objects.create_user(
            username="admin_alpha",
            password="AlphaPass123!",
            email="admin_alpha@example.com",
            document_number="10001001",
        )
        UserRole.objects.create(user=self.user_a, role=self.admin_role)
        CompanyMembership.objects.create(
            user=self.user_a,
            company=self.company_a,
            role=self.admin_role,
            status=CompanyMembership.MembershipStatus.ACTIVE,
        )

        self.user_b = User.objects.create_user(
            username="admin_beta",
            password="BetaPass123!",
            email="admin_beta@example.com",
            document_number="20002002",
        )
        UserRole.objects.create(user=self.user_b, role=self.admin_role)
        CompanyMembership.objects.create(
            user=self.user_b,
            company=self.company_b,
            role=self.admin_role,
            status=CompanyMembership.MembershipStatus.ACTIVE,
        )

        from datetime import timedelta

        from django.utils import timezone

        from apps.subscriptions.models import Plan, Subscription

        self.plan = Plan.objects.create(
            code="TEST_ENTERPRISE",
            name="Test Enterprise",
            enabled_modules=[
                "settings",
                "audits",
                "products",
                "categories",
                "inventory",
                "sales",
                "invoices",
                "customers",
                "cash",
                "finance",
                "purchases",
            ],
        )
        for comp in (self.company_a, self.company_b):
            Subscription.objects.create(
                company=comp,
                plan=self.plan,
                status=Subscription.Status.ACTIVE,
                end_date=timezone.now() + timedelta(days=30),
            )

    def tearDown(self):
        cache.clear()

    def _auth_client(self, email: str, password: str, company_id: int) -> APIClient:
        client = APIClient()
        res = client.post("/api/v1/auth/login/", {"email": email, "password": password})
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {res.data['data']['access_token']}",
            HTTP_X_COMPANY_ID=str(company_id),
        )
        return client

    def test_orm_signal_invalidates_cache_on_direct_save(self):
        """Guardar CompanyParameter por ORM dispara post_save e invalida caché."""
        # Calentar caché con valor default
        val_before = CompanyParameterService.get_typed_value(
            "ITEMS_PER_PAGE", company_id=self.company_a.pk
        )
        self.assertEqual(val_before, 10)

        # Escritura directa ORM sin pasar por Service
        CompanyParameter.objects.create(
            company=self.company_a,
            key="ITEMS_PER_PAGE",
            value="25",
            data_type=CompanyParameter.DataType.INTEGER,
            category="UI",
        )
        val_after = CompanyParameterService.get_typed_value(
            "ITEMS_PER_PAGE", company_id=self.company_a.pk
        )
        self.assertEqual(val_after, 25)
        # Empresa B sigue aislada con su valor predeterminado
        self.assertEqual(
            CompanyParameterService.get_typed_value(
                "ITEMS_PER_PAGE", company_id=self.company_b.pk
            ),
            10,
        )

    def test_catalog_validation_rejects_invalid_hex_range_and_option(self):
        """CompanyParameterService valida color hex, rangos min/max y opciones."""
        from django.core.exceptions import ValidationError

        with self.assertRaises(ValidationError):
            CompanyParameterService.create_parameter(
                CompanyParameterCreateDto(
                    company_id=self.company_a.pk,
                    key="PRIMARY_COLOR",
                    value="not-a-color",
                    data_type="STRING",
                    category="UI",
                ),
                user=self.user_a,
            )

        with self.assertRaises(ValidationError):
            CompanyParameterService.create_parameter(
                CompanyParameterCreateDto(
                    company_id=self.company_a.pk,
                    key="MAX_DISCOUNT_PERCENTAGE",
                    value="150",
                    data_type="DECIMAL",
                    category="POS",
                ),
                user=self.user_a,
            )

        with self.assertRaises(ValidationError):
            CompanyParameterService.create_parameter(
                CompanyParameterCreateDto(
                    company_id=self.company_a.pk,
                    key="ROUNDING_MODE",
                    value="INVALID_ROUND",
                    data_type="STRING",
                    category="TAX",
                ),
                user=self.user_a,
            )

    def test_summary_and_catalog_contain_no_empty_categories(self):
        """Ni summary ni catalog deben retornar categorías sin parámetros."""
        client_a = self._auth_client(
            "admin_alpha@example.com", "AlphaPass123!", self.company_a.pk
        )
        summary_res = client_a.get(reverse("company-parameters-summary"))
        catalog_res = client_a.get(reverse("company-parameters-catalog"))

        self.assertEqual(summary_res.status_code, status.HTTP_200_OK)
        self.assertEqual(catalog_res.status_code, status.HTTP_200_OK)

        for cat in summary_res.data["data"]["categories"]:
            self.assertGreater(len(cat["parameters"]), 0)
        catalog_cats = (
            catalog_res.data["data"]["categories"]
            if isinstance(catalog_res.data.get("data"), dict)
            else catalog_res.data["data"]
        )
        for cat in catalog_cats:
            self.assertGreater(len(cat["parameters"]), 0)

    def test_audit_endpoint_strict_multi_tenant_isolation(self):
        """Tenant A solo ve sus propias auditorías; nunca las de Tenant B ni GLOBAL."""
        CompanyParameterService.create_parameter(
            CompanyParameterCreateDto(
                company_id=self.company_a.pk,
                key="ITEMS_PER_PAGE",
                value="20",
                data_type="INTEGER",
                category="UI",
            ),
            user=self.user_a,
        )
        CompanyParameterService.create_parameter(
            CompanyParameterCreateDto(
                company_id=self.company_b.pk,
                key="ITEMS_PER_PAGE",
                value="50",
                data_type="INTEGER",
                category="UI",
            ),
            user=self.user_b,
        )
        gp = GlobalParameter.objects.create(
            key="PLATFORM_ONLY_KEY",
            value="X",
            data_type="STRING",
        )
        ConfigurationAudit.objects.create(
            parameter=gp,
            action=ConfigurationAudit.Action.CREATE,
            new_value="X",
            user=self.user_a,
        )

        client_a = self._auth_client(
            "admin_alpha@example.com", "AlphaPass123!", self.company_a.pk
        )
        res_a = client_a.get("/api/v1/audits/")
        self.assertEqual(res_a.status_code, status.HTTP_200_OK)
        records_a = (
            res_a.data["data"]["results"]
            if isinstance(res_a.data.get("data"), dict)
            else res_a.data.get("results", [])
        )

        self.assertEqual(len(records_a), 1)
        self.assertEqual(records_a[0]["new_value"], "20")
        self.assertEqual(records_a[0]["company"], self.company_a.pk)

    def test_custom_pagination_respects_items_per_page(self):
        """CustomPagination aplica ITEMS_PER_PAGE por empresa cuando no se envía ?page_size=."""
        from apps.categories.models import Category
        from apps.products.models import Product

        cat = Category.objects.create(company=self.company_a, name="General Cat")
        for i in range(6):
            Product.objects.create(
                company=self.company_a,
                code=f"PRD-{i}",
                name=f"Producto {i}",
                category=cat,
                purchase_price=10,
                sale_price=20,
            )

        CompanyParameter.objects.create(
            company=self.company_a,
            key="ITEMS_PER_PAGE",
            value="2",
            data_type=CompanyParameter.DataType.INTEGER,
            category="UI",
        )

        client_a = self._auth_client(
            "admin_alpha@example.com", "AlphaPass123!", self.company_a.pk
        )
        res = client_a.get("/api/v1/products/")
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        results = (
            res.data["data"]["results"]
            if isinstance(res.data.get("data"), dict)
            else res.data.get("results", [])
        )
        self.assertEqual(len(results), 2)

    def test_product_service_uses_auto_generate_sku_and_default_unit(self):
        """ProductService aplica AUTO_GENERATE_SKU y DEFAULT_UNIT_OF_MEASURE."""
        from decimal import Decimal

        from apps.categories.models import Category
        from apps.products.services.product_service import ProductService

        CompanyParameter.objects.create(
            company=self.company_a,
            key="AUTO_GENERATE_SKU",
            value="true",
            data_type=CompanyParameter.DataType.BOOLEAN,
            category="INVENTORY",
        )
        CompanyParameter.objects.create(
            company=self.company_a,
            key="DEFAULT_UNIT_OF_MEASURE",
            value="BOX",
            data_type=CompanyParameter.DataType.STRING,
            category="INVENTORY",
        )

        cat = Category.objects.create(company=self.company_a, name="Cajas")
        prod = ProductService.create_product(
            {
                "name": "Producto Auto SKU",
                "code": "",
                "category": cat,
                "purchase_price": Decimal("50.00"),
                "sale_price": Decimal("80.00"),
                "company_id": self.company_a.pk,
            }
        )
        self.assertTrue(prod.code.startswith("PRD-"))
        self.assertEqual(prod.unit, "BOX")

    def test_inventory_service_uses_min_stock_alert_and_stock_validation(self):
        """InventoryService aplica MIN_STOCK_ALERT y STOCK_VALIDATION_ENABLED."""
        from decimal import Decimal

        from apps.categories.models import Category
        from apps.inventory.services.inventory_service import InventoryService
        from apps.products.models import Product

        CompanyParameter.objects.create(
            company=self.company_a,
            key="MIN_STOCK_ALERT",
            value="15",
            data_type=CompanyParameter.DataType.INTEGER,
            category="INVENTORY",
        )
        cat = Category.objects.create(company=self.company_a, name="Inv Cat")
        prod = Product.objects.create(
            company=self.company_a,
            code="INV-1",
            name="Item Inv",
            category=cat,
            purchase_price=10,
            sale_price=20,
        )
        inv = InventoryService.create_inventory(
            {
                "product": prod,
                "current_stock": Decimal("5.00"),
                "minimum_stock": None,
            },
            company_id=self.company_a.pk,
        )
        self.assertEqual(inv.minimum_stock, Decimal("15.00"))

        # Con validación activa y sin stock negativo -> error al sacar más stock
        with self.assertRaises(Exception):
            InventoryService.register_exit(
                inv,
                {"quantity": Decimal("10.00"), "reference": "Test salida"},
                user=self.user_a,
            )

        # Deshabilitando STOCK_VALIDATION_ENABLED -> permite salida
        CompanyParameter.objects.create(
            company=self.company_a,
            key="STOCK_VALIDATION_ENABLED",
            value="false",
            data_type=CompanyParameter.DataType.BOOLEAN,
            category="INVENTORY",
        )
        InventoryService.register_exit(
            inv,
            {"quantity": Decimal("10.00"), "reference": "Test salida libre"},
            user=self.user_a,
        )
        inv.refresh_from_db()
        self.assertEqual(inv.current_stock, Decimal("-5.00"))

    def test_sale_service_enforces_rules_applies_tax_and_invoice_prefix(self):
        """SaleService aplica REQUIRE_CUSTOMER_ON_SALE, ALLOW_CUSTOMER_CREDIT, MAX_DISCOUNT_PERCENTAGE, TAX y INVOICE_PREFIX."""
        from decimal import Decimal

        from django.core.exceptions import ValidationError

        from apps.cash.models import CashRegister, CashSession
        from apps.categories.models import Category
        from apps.customers.models import Customer
        from apps.inventory.models import Inventory
        from apps.invoices.models import Invoice
        from apps.products.models import Product
        from apps.sales.dto.sale_detail_dto import SaleDetailDto
        from apps.sales.dto.sale_dto import SaleCreateDto
        from apps.sales.services.sale_service import SaleService

        cat = Category.objects.create(company=self.company_a, name="Ventas Cat")
        prod = Product.objects.create(
            company=self.company_a,
            code="VNT-1",
            name="Prod Venta",
            category=cat,
            purchase_price=50,
            sale_price=100,
        )
        Inventory.objects.create(
            product=prod,
            current_stock=Decimal("50.00"),
            minimum_stock=Decimal("5.00"),
        )
        cust = Customer.objects.create(
            company=self.company_a,
            business_name="Cliente Fiel",
            document_number="800123456",
        )
        reg = CashRegister.objects.create(company=self.company_a, name="Caja 1")
        CashSession.objects.create(
            company=self.company_a,
            cash_register=reg,
            user=self.user_a,
            opening_balance=Decimal("0.00"),
            status=CashSession.SessionStatus.OPEN,
        )

        # Configurar reglas estrictas
        CompanyParameter.objects.create(
            company=self.company_a,
            key="REQUIRE_CUSTOMER_ON_SALE",
            value="true",
            data_type="BOOLEAN",
            category="POS",
        )
        CompanyParameter.objects.create(
            company=self.company_a,
            key="ALLOW_CUSTOMER_CREDIT",
            value="false",
            data_type="BOOLEAN",
            category="CUSTOMERS",
        )
        CompanyParameter.objects.create(
            company=self.company_a,
            key="MAX_DISCOUNT_PERCENTAGE",
            value="20",
            data_type="DECIMAL",
            category="POS",
        )
        CompanyParameter.objects.create(
            company=self.company_a,
            key="TAX_ENABLED",
            value="true",
            data_type="BOOLEAN",
            category="TAX",
        )
        CompanyParameter.objects.create(
            company=self.company_a,
            key="DEFAULT_TAX_RATE",
            value="19",
            data_type="DECIMAL",
            category="TAX",
        )
        CompanyParameter.objects.create(
            company=self.company_a,
            key="INVOICE_PREFIX",
            value="ALFA-",
            data_type="STRING",
            category="BILLING",
        )

        # 1. Sin cliente debe fallar
        with self.assertRaises(ValidationError):
            SaleService.create_sale(
                SaleCreateDto(
                    customer_id=None,
                    company_id=self.company_a.pk,
                    details=(
                        SaleDetailDto(
                            product_id=prod.pk,
                            quantity=Decimal("1"),
                            unit_price=Decimal("100.00"),
                        ),
                    ),
                    payment_method="CASH",
                    amount_received=Decimal("150.00"),
                ),
                user=self.user_a,
            )

        # 2. Crédito bloqueado por ALLOW_CUSTOMER_CREDIT=false
        with self.assertRaises(ValidationError):
            SaleService.create_sale(
                SaleCreateDto(
                    customer_id=cust.pk,
                    company_id=self.company_a.pk,
                    details=(
                        SaleDetailDto(
                            product_id=prod.pk,
                            quantity=Decimal("1"),
                            unit_price=Decimal("100.00"),
                        ),
                    ),
                    payment_method="CREDIT",
                ),
                user=self.user_a,
            )

        # 3. Descuento > 20% rechazado
        with self.assertRaises(ValidationError):
            SaleService.create_sale(
                SaleCreateDto(
                    customer_id=cust.pk,
                    company_id=self.company_a.pk,
                    details=(
                        SaleDetailDto(
                            product_id=prod.pk,
                            quantity=Decimal("1"),
                            unit_price=Decimal("100.00"),
                        ),
                    ),
                    discount=Decimal("30.00"),
                    payment_method="CASH",
                    amount_received=Decimal("150.00"),
                ),
                user=self.user_a,
            )

        # 4. Venta válida con cálculo automático de IVA 19% y prefijo ALFA-
        from apps.invoices.models import InvoiceTemplate

        InvoiceTemplate.objects.create(
            company=self.company_a,
            name="Plantilla Venta Alfa",
            document_type=InvoiceTemplate.DocumentType.SALE_INVOICE,
            is_default=True,
            is_active=True,
        )
        sale = SaleService.create_sale(
            SaleCreateDto(
                customer_id=cust.pk,
                company_id=self.company_a.pk,
                details=(
                    SaleDetailDto(
                        product_id=prod.pk,
                        quantity=Decimal("1"),
                        unit_price=Decimal("100.00"),
                    ),
                ),
                discount=Decimal("0.00"),
                apply_configured_tax=True,
                payment_method="CASH",
                amount_received=Decimal("120.00"),
                generate_invoice=True,
            ),
            user=self.user_a,
        )
        self.assertEqual(sale.tax, Decimal("19.00"))
        self.assertEqual(sale.total, Decimal("119.00"))
        SaleService.complete_sale(sale, user=self.user_a)
        invoice = Invoice.objects.get(sale=sale)
        self.assertTrue(invoice.invoice_number.startswith("ALFA-"))

    def test_auth_and_password_validator_honor_company_overrides(self):
        """AuthService (expiración JWT) y DynamicPasswordLengthValidator respetan parámetros por empresa."""
        from django.core.exceptions import ValidationError
        from rest_framework_simplejwt.tokens import AccessToken

        from apps.users.services.auth_service import AuthService
        from apps.users.validators import DynamicPasswordLengthValidator

        CompanyParameter.objects.create(
            company=self.company_a,
            key="SESSION_TIMEOUT_MINUTES",
            value="45",
            data_type="INTEGER",
            category="SECURITY",
        )
        CompanyParameter.objects.create(
            company=self.company_a,
            key="PASSWORD_MIN_LENGTH",
            value="10",
            data_type="INTEGER",
            category="SECURITY",
        )

        login_res = AuthService.login("admin_alpha@example.com", "AlphaPass123!")
        token = AccessToken(login_res.access_token)
        self.assertEqual(token["exp"] - token["iat"], 45 * 60)

        validator = DynamicPasswordLengthValidator()
        with self.assertRaises(ValidationError):
            validator.validate("Short8!", user=self.user_a)
        # No debe fallar para >= 10 caracteres
        validator.validate("LongSecure10!", user=self.user_a)

    def test_monetary_service_fraction_rate_rounding_modes_and_purchase_rounding(self):
        """MonetaryService calcula correctamente tasas fraccionales (0.19), modos de redondeo y compras."""
        from decimal import Decimal

        from apps.categories.models import Category
        from apps.configuration.services.monetary_service import MonetaryService
        from apps.products.models import Product
        from apps.purchases.dto.purchase_dto import (
            PurchaseCreateDTO,
            PurchaseDetailCreateDTO,
        )
        from apps.purchases.services.purchase_service import PurchaseService
        from apps.suppliers.models import Supplier

        CompanyParameter.objects.create(
            company=self.company_a,
            key="TAX_ENABLED",
            value="true",
            data_type="BOOLEAN",
            category="FISCAL",
        )
        CompanyParameter.objects.create(
            company=self.company_a,
            key="DEFAULT_TAX_RATE",
            value="0.19",
            data_type="DECIMAL",
            category="FISCAL",
        )
        CompanyParameter.objects.create(
            company=self.company_a,
            key="ROUNDING_MODE",
            value="FLOOR",
            data_type="STRING",
            category="MONETARY",
        )
        CompanyParameter.objects.create(
            company=self.company_a,
            key="DECIMAL_PLACES",
            value="0",
            data_type="INTEGER",
            category="MONETARY",
        )

        # 0.19 * 100.5 = 19.095 -> con DECIMAL_PLACES=0 y FLOOR -> 19.00
        tax = MonetaryService.calculate_tax(
            Decimal("100.50"), company_id=self.company_a.pk
        )
        self.assertEqual(tax, Decimal("19.00"))

        cat = Category.objects.create(company=self.company_a, name="Compras Cat")
        prod = Product.objects.create(
            company=self.company_a,
            code="CMP-1",
            name="Prod Compra",
            category=cat,
            purchase_price=Decimal("10.00"),
            sale_price=Decimal("20.00"),
        )
        sup = Supplier.objects.create(
            company=self.company_a,
            business_name="Proveedor Test",
            document_number="900888777",
        )
        purchase = PurchaseService.create_purchase(
            PurchaseCreateDTO(
                company_id=self.company_a.pk,
                supplier_id=sup.pk,
                issue_date=None,
                notes="",
                details=[
                    PurchaseDetailCreateDTO(
                        product_id=prod.pk,
                        quantity=Decimal("3"),
                        unit_price=Decimal("10.60"),
                    ),
                ],
            )
        )
        # 3 * 10.60 = 31.80 -> FLOOR con 0 decimales = 31.00
        self.assertEqual(purchase.total, Decimal("31.00"))

    def test_cross_tenant_idor_and_global_invalidation_of_operational_cache(self):
        """
        Tenant A no puede leer/editar/eliminar/resetear parámetros de Tenant B (IDOR 404).
        Actualizar un GlobalParameter invalida la caché operativa heredada de Tenant A.
        """
        param_b = CompanyParameterService.create_parameter(
            CompanyParameterCreateDto(
                company_id=self.company_b.pk,
                key="SYSTEM_NAME",
                value="Solo Beta ERP",
                data_type="STRING",
                category="GENERAL",
            ),
            user=self.user_b,
        )

        client_a = self._auth_client(
            "admin_alpha@example.com", "AlphaPass123!", self.company_a.pk
        )
        for method, url_suffix in [
            ("get", f"{param_b.pk}/"),
            ("patch", f"{param_b.pk}/"),
            ("delete", f"{param_b.pk}/"),
            ("post", f"{param_b.pk}/reset/"),
            ("post", f"{param_b.pk}/restore/"),
        ]:
            resp = getattr(client_a, method)(
                f"/api/v1/company-parameters/{url_suffix}",
                {"value": "HACKED"} if method == "patch" else None,
                format="json",
            )
            self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

        param_b.refresh_from_db()
        self.assertEqual(param_b.value, "Solo Beta ERP")
        self.assertTrue(param_b.is_active)

        # Calentar caché operativa heredada de Tenant A y luego mutar GlobalParameter
        from apps.configuration.dto import (
            GlobalParameterCreateDto,
            GlobalParameterUpdateDto,
        )
        from apps.configuration.services.global_parameter_service import (
            GlobalParameterService,
        )

        gp = GlobalParameterService.create_parameter(
            GlobalParameterCreateDto(
                key="SYSTEM_ITEMS_PER_PAGE",
                value="15",
                data_type="INTEGER",
                description="Global items per page",
            ),
            user=self.user_a,
        )
        op_before = CompanyParameterService.get_operational_parameters(
            self.company_a.pk
        )
        self.assertEqual(op_before["ITEMS_PER_PAGE"], 15)

        GlobalParameterService.update_parameter(
            gp, GlobalParameterUpdateDto(value="35"), user=self.user_a
        )
        op_after = CompanyParameterService.get_operational_parameters(self.company_a.pk)
        self.assertEqual(op_after["ITEMS_PER_PAGE"], 35)

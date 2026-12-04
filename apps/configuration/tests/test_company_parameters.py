from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient

from apps.company_info.models import CompanyInfo
from apps.configuration.constants import COMPANY_PARAMETERS_CATALOG
from apps.configuration.models import CompanyParameter, ConfigurationAudit, GlobalParameter
from apps.configuration.selectors.company_parameter_selector import (
    CompanyParameterSelector,
)
from apps.configuration.services import CompanyParameterService, ConfigurationCacheService
from apps.configuration.dto import (
    CompanyParameterBulkItemDto,
    CompanyParameterCreateDto,
    CompanyParameterUpdateDto,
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
            cat_entry = COMPANY_PARAMETERS_CATALOG[catalog_key]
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
        param = CompanyParameter.objects.create(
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
        param = CompanyParameter.objects.create(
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

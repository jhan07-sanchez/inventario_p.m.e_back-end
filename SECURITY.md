# Política y Directrices de Seguridad - Inventario P.M.E.

## 1. Aislamiento Multi-Tenant (Protección Anti-IDOR y Fuga de Datos)

1. **Principio Fail-Closed:**
   - Si una petición no define de forma inequívoca el inquilino activo (`X-Company-ID`), y el usuario pertenece a más de una empresa, el sistema deniega el acceso con `PermissionDenied` (HTTP 403).
   - Parámetros `?company_id=` no autorizados son rechazados con HTTP 403 en `TenantContextMiddleware`, y los `company`/`company_id` enviados en payloads de creación son ignorados/sobreescritos desde la empresa autenticada en la vista.
   - Queda estrictamente prohibido el uso de fallbacks como `company_id__in` que mezclen datos de diferentes organizaciones, consultas huérfanas (`company__isnull=True` en cuentas financieras), o caídas de `CompanyInfoViewSet.current()` a `CompanyInfo.objects.first()`.
   - Eliminación total de cualquier bypass condicional histórico basado en `company_id == 1`.

2. **Anti-IDOR / Anti-BOLA y Inmutabilidad del Inquilino:**
   - Todos los endpoints de detalle, actualización, eliminación, restauración (`restore`) y acciones operativas filtran el objeto mediante la empresa activa antes de operar, retornando **HTTP 404** frente a IDs de otra empresa.
   - La propiedad `company_id` de cualquier entidad `TenantModel` no puede ser modificada tras su creación. Cualquier intento de alteración en `TenantModel.save()` genera `ValidationError`.
   - `InvoiceTemplate` preserva `company=None` únicamente para plantillas globales del sistema; los usuarios de empresa pueden leerlas pero no mutarlas ni eliminarlas (`404`).

3. **Validación Cruzada de Relaciones Tenant, Permisos y Límites Globales:**
   - Tanto los servicios específicos como `BaseService.validate_cross_tenant_integrity()` / `TenantService.validate_cross_tenant_integrity()` delegan en `apps.core.tenant.ensure_belongs_to_company`, validando relaciones directas e indirectas (`product`, `account`, `cash_register`, `cash_session`) contra la empresa activa.
   - `HasPermission` (`apps.core.security`) y `BaseRolePermission` (`apps.core.permissions.base_permission`) propagan explícitamente el `company_id` autorizado al `PermissionService`, garantizando aislamiento RBAC por empresa.
   - `GlobalParameterViewSet` restringe creación, edición, borrado y restauración a `IsSaaSSuperuser`.
   - `Role` soporta nombres homónimos entre empresas distintas manteniendo unicidad global parcial (`unique_global_role_name` cuando `company IS NULL`), e impide a usuarios no superadministradores alterar roles globales del sistema (`403`).
   - La clave `Idempotency-Key` se aísla por `(company_scope, user, scope, idempotency_key)` para evitar colisiones o reutilización de respuestas entre empresas o usuarios.
   - `AuthActivateAccountView` utiliza tokens temporales de un solo uso (`default_token_generator`) invalidados inmediatamente al actualizar la contraseña, con limitación de tasa (`auth_login`: 5/min).

---

## 2. Autenticación y Mitigación de Enumeración de Usuarios

1. **Protección Anti-Enumeración en Login (`AuthService.login`):**
   - La autenticación de credenciales (`authenticate()`) se ejecuta con tiempo constante antes de exponer si una cuenta está bloqueada temporalmente por intentos fallidos.
   - Peticiones con credenciales inválidas retornan invariablemente `InvalidCredentialsException` (HTTP 401), imposibilitando determinar si el correo existe o su estado de bloqueo.
   - El bloqueo por fuerza bruta (`AccountLockedException`) solo es visible cuando el usuario legítimo suministra la contraseña correcta durante el período de penalización.

2. **Carga Segura de Archivos (Anti-XSS y Anti-Malware):**
   - En `CompanyInfoService.validate_logo_file`:
     - Se excluyen formatos basados en XML/texto como SVG (`image/svg+xml`) para mitigar ataques de Stored XSS y XXE.
     - Se valida la integridad binaria del archivo mediante `Pillow` (`Image.open(f).verify()`), comprobando cabeceras mágicas y checksums de chunks reales.
     - Límite estricto de tamaño de 2MB.

3. **Rate Limiting y Throttling:**
   - Configurado en `REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]`:
     - `auth_login`: 5 peticiones por minuto.
     - `auth_refresh`: 10 peticiones por minuto.
     - `saas_impersonate`: 10 peticiones por minuto.
     - `saas_action`: 20 peticiones por minuto.

---

## 3. Controles de Integridad Financiera y RBAC Granular

1. **Separación de Permisos en Anulaciones (`SaleViewSet.cancel`):**
   - Cancelar ventas pendientes (`PENDING`/`DRAFT`) autoriza `sales.update` o `sales.cancel`.
   - Anular ventas completadas (`COMPLETED`) exige estrictamente el permiso `sales.cancel` validado en backend y motivo obligatorio (`>= 5` caracteres) almacenado en `AuditLog`, notas del documento y `HistoricalRecords`.
2. **Protección contra Bypass entre Módulos:**
   - Los movimientos de Tesorería con `origin_type` comercial (`SALE`, `PURCHASE`) o `TRANSFER` rechazan el reverso manual en `/api/v1/finance/movements/{id}/reverse/`.
   - Las facturas o tickets `ISSUED` asociados a una venta `COMPLETED` bloquean la anulación o desactivación aislada desde `/api/v1/invoices/`.
3. **Respeto a Sesiones de Caja Cerradas e Idempotencia Financiera:**
   - Ni la anulación de ventas ni la reversión de abonos alteran una `CashSession` cerrada (`CLOSED`); la compensación ocurre mediante contra-movimiento trazable en Tesorería.
   - `pay`, `reverse_payment`, `cancel` y `quick-sale` verifican pertenencia de cliente, cuenta financiera y sesión de caja a la empresa activa (`ensure_belongs_to_company`) e idempotencia HTTP transaccional (`Idempotency-Key`).

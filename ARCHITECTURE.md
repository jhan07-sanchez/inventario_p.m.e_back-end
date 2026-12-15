# Arquitectura Técnica del Backend - Inventario P.M.E.

## 1. Visión General
**Inventario P.M.E.** es un sistema ERP SaaS empresarial multiempresa basado en:
- **Python 3.13 / Django 6.0.7**
- **Django REST Framework 3.17.1**
- **PostgreSQL en Supabase** con PgBouncer en pool transaccional.
- **Arquitectura Multi-Tenant:** Shared Database + Shared Schema con particionamiento lógico estricto por `company_id`.

---

## 2. Principios de Diseño y Capas (Clean Architecture)

El sistema implementa una arquitectura modular desacoplada:

```
[ HTTP Request (JWT + X-Company-ID) ]
               │
               ▼
   [ TenantContextMiddleware ] ──> Inyecta company_id en request & contextvars
               │
               ▼
        [ BaseViewSet ] ────────> Aislamiento Fail-Closed en isolate_queryset()
               │
         ┌─────┴───────────────┐
         ▼                     ▼
   [ Selector ]            [ Service ]
(Lecturas puras ORM)   (Transacciones atómicas, locks, mutaciones)
         │                     │
         └─────────┬───────────┘
                   ▼
             [ Model / DB ]
```

### Reglas de Capas y Núcleo Compartido (`apps.core`):
1. **Modelos (`apps/*/models/` y `apps.core.models`):**
   - Los modelos transversales parten de `BaseModel` (auditoría temporal y soft delete `deleted_at`) y `ActiveModel` (`is_active`, `soft_delete()`, `restore()`).
   - Todos los modelos de datos de empresa heredan de `TenantModel`, que exige `company` e implementa inmutabilidad de `company_id` mediante `from_db()` + `save()` sin consultas adicionales.
2. **Selectores (`apps/*/selectors/` y `BaseSelector` / `TenantSelector`):**
   - Responsables exclusivos de consultas de lectura.
   - Aplican `select_related`, `prefetch_related` y subconsultas `Exists` (ej. `DashboardMetricsService` en `latest_sales`) para prevenir N+1.
   - Todo selector acepta `company_id` y confina las consultas al inquilino activo.
3. **Servicios (`apps/*/services/` y `BaseService` / `TenantService`):**
   - Encapsulan toda la lógica de negocio y mutaciones de estado.
   - `BaseService` y `TenantService` delegan la validación cruzada multi-tenant en `apps.core.tenant.ensure_belongs_to_company` (cubriendo tanto modelos con `company_id` directo como relaciones indirectas: `product`, `account`, `cash_register`, `cash_session`).
   - Decorados con `@transaction.atomic` y bloqueos pesimistas (`select_for_update()`) para operaciones críticas de inventario, caja, pagos, secuencias (`CompanySequenceService`) y suscripciones.
4. **Vistas / ViewSets (`apps/*/views/` y `apps.core.views.base_viewset`):**
   - Heredan de `BaseViewSet`, `BaseGenericViewSet` o `BaseReadOnlyViewSet` (`BaseResponseMixin` + `TenantIsolationMixin`).
   - El método `isolate_queryset()` aplica una política **Fail-Closed**: si un usuario con múltiples empresas activas no envía `X-Company-ID`, la petición es denegada (`PermissionDenied 403`), evitando cualquier mezcla accidental de datos.
   - Reutilizan utilidades compartidas de `apps.core.helpers` (`parse_bool`), respuestas uniformes (`ApiResponse`) y paginación estándar (`CustomPagination`).

---

## 3. Caché, Base de Datos (PgBouncer) y Concurrencia Multi-Worker

- **PostgreSQL + PgBouncer Transaction Pooler (`config/settings/base.py`):**
  - Configurado con `CONN_MAX_AGE=0`, `CONN_HEALTH_CHECKS=True` y `DISABLE_SERVER_SIDE_CURSORS=True` para compatibilidad segura con el pooler transaccional de Supabase (puerto `6543`).
  - Las mutaciones críticas en servicios (`InventoryService`, `SaleService`, `PurchaseService`, `PurchasePaymentService`, `CashSessionService`, `CashMovementService`, `InvoiceService`, `InvoiceTemplateService`, `FinancialMovementService`, `FinancialReconciliationService`, `FinancialTransferService`, `SaaSSubscriptionService`) usan `@transaction.atomic` y bloqueos pesimistas (`select_for_update()`).
- **Caché multi-worker (`config/settings/production.py`):**
  - Soporta `DatabaseCache` compartido en PostgreSQL mediante `USE_DATABASE_CACHE=True` (requiere `python manage.py createcachetable`), además de compatibilidad con `REDIS_URL` si está configurado o `LocMemCache` como respaldo en desarrollo/testing.
  - Invalidación versionada y prefijada por empresa (`company_info_{id}`, `invoice_default_template_{cid}_{type}`, `user_permissions_{uid}_{cid}`, `finance_dash_{cid}_v{ver}_...`), eliminando llamadas globales destructivas a `cache.clear()`.

---

## 4. Idempotencia HTTP Transaccional Global

- **Modelo y Servicio (`apps.core.models.IdempotencyKey`, `apps.core.services.IdempotencyService`):**
  - Clave única compuesta por `(company_scope, user, scope, idempotency_key)` con payload hash SHA-256 canónico (`method`, `path`, `query`, `company_scope`, `body` con soporte seguro para `UploadedFile`).
  - **Cobertura automática universal (`BaseResponseMixin.initial()`):** Todos los ViewSets mutables basados en `BaseViewSet`, `BaseGenericViewSet` y `SubscriptionViewSet` aplican protección automática en métodos `POST`, `PUT`, `PATCH` y `DELETE` cuando el cliente envía el encabezado `Idempotency-Key` (excluyendo acciones de solo vista previa como `preview` / `preview_draft`), protegiendo llamadas anidadas mediante `request._idempotency_active` para evitar doble bloqueo.
  - **Ámbitos explícitos críticos (`BaseResponseMixin.run_idempotent()`):** Ventas (`create`, `complete`, `cancel`, y `quick-sale` con `required=True`), compras (`create`, `confirm`, `receive`, `complete`, `cancel`, `pay`), sesiones y movimientos de caja (`open`, `close`, `add_movement`), facturación (`create`, `issue`, `cancel`), inventario (`entry`, `exit`, `adjustment`), tesorería (`FinancialMovement`, `FinancialTransfer`, `FinancialReconciliation` `create`/`close`) y suscripciones (`change_plan`).
  - Reintentos idénticos devuelven la respuesta original (`X-Idempotency-Replayed: true`) sin re-ejecutar mutaciones; payloads distintos bajo la misma clave retornan `409 IDEMPOTENCY_CONFLICT`; respuestas no exitosas liberan la clave `IN_PROGRESS` para reintento seguro.

---

## 5. Auditoría y Trazabilidad

- **`AuditMiddleware`:** Captura peticiones mutantes (`POST`, `PUT`, `PATCH`, `DELETE`), enmascara campos confidenciales (`password`, `token`, `secret`) y despacha la persistencia sin bloquear la respuesta HTTP.
- **`django-simple-history` y `/api/v1/history/` (`SystemHistoryViewSet`):**
  - Cobertura `HistoricalRecords` completa en usuarios, roles, membresías, empresas, parámetros (`GlobalParameter`, `CompanyParameter`), catálogo/contactos (`Category`, `Product`, `Customer`, `Supplier`), inventario, compras, ventas, facturación, caja, pagos, finanzas/tesorería y suscripciones (`Plan`, `Subscription`, `SubscriptionPayment`).
  - Las consultas en `SystemHistoryViewSet` aplican aislamiento estricto por `company_id` (y restringen `?model=plan` únicamente a superusuarios).

---

## 6. Ciclo Comercial y Financiero (Ventas, Facturación, Caja, Tesorería y Cartera)

1. **Máquina de Estados de Venta (`Sale.SaleStatus`) y Documentos (`Invoice.Status`):**
   - `PENDING -> COMPLETED | CANCELLED` (requiere `sales.update` / `sales.complete`).
   - `COMPLETED -> CANCELLED` (requiere estrictamente `sales.cancel` y motivo obligatorio `>= 5` caracteres, registrado en `AuditLog`, `Sale.notes` e historial `simple_history`).
   - Las ventas en `CANCELLED` son inmutables y no pueden reactivarse.
   - `SaleService.cancel_sale()` coordina atómicamente: devolución de inventario con bloqueo determinista (`select_for_update`), anulación de **todos** los documentos emitidos (`SALE_INVOICE` y `POS_TICKET`), reversión/cancelación de `Payment`, contra-movimiento en Tesorería (`FinancialMovementService.reverse_movement(..., allow_commercial_origin=True)`), egreso en caja abierta o **compensación directa en Tesorería cuando la sesión original está cerrada** (sin mutar jamás turnos cerrados), e invalidación post-commit de caché.

2. **Integridad Cruzada entre Módulos:**
   - `FinancialMovementService.reverse_movement()` bloquea el reverso manual directo desde Tesorería para movimientos con `origin_type` en (`SALE`, `PURCHASE`, `TRANSFER`).
   - `InvoiceService.cancel_invoice()` y `deactivate_invoice()` impiden anular o desactivar documentos emitidos (`ISSUED`) respaldados por una venta `COMPLETED` fuera de `SaleService`.

3. **Numeración Documental Multi-Tenant (`CompanySequenceService`):**
   - Consecutivos atómicos e independientes por `(company, document_type)` mediante `select_for_update()` y semilla histórica (`_calculate_initial_seed()`) para `SALE` (`VTA-...`), `INVOICE` (`FAC-...`), `POS_TICKET` (`TCK-...`) y demás documentos comerciales, eliminando dependencias de `pk` globales o `last() + 1`.

4. **Cartera, Ventas a Crédito y Recaudos (`SalePaymentService`):**
   - Toda venta con `payment_method=CREDIT` exige cliente válido en backend para gestionar su cuenta por cobrar, sin importar si su documento es `SALE_INVOICE` o `POS_TICKET`.
   - `SalePaymentService` (`POST /api/v1/sales/{id}/pay/`, `GET /api/v1/sales/{id}/payments/`, `POST /api/v1/sales/{id}/payments/{payment_id}/reverse/`, `GET /api/v1/sales/receivables/`) gestiona abonos parciales, liquidación total, validaciones anti-sobrepago, vencimientos (`Invoice.due_date`), reversión trazable de recaudos y protección de turnos cerrados.
   - `FinanceDashboardSelector.get_dashboard_metrics()` agrega cartera activa y vencida incluyendo ventas a crédito emitidas con `POS_TICKET` y compatibilidad con facturas `SALE_INVOICE`.

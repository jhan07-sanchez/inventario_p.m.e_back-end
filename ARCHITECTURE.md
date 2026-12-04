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

### Reglas de Capas:
1. **Modelos (`apps/*/models/`):**
   - Todos los modelos de datos de empresa heredan de `TenantModel` (que a su vez extiende `ActiveModel`).
   - `TenantModel` implementa inmutabilidad de `company_id` en memoria mediante `from_db()` sin sobrecosto de consultas N+1.
2. **Selectores (`apps/*/selectors/`):**
   - Responsables exclusivos de consultas de lectura.
   - Aplican `select_related` y `prefetch_related` para prevenir N+1.
   - Todo selector acepta `company_id` y confina las consultas al inquilino activo.
3. **Servicios (`apps/*/services/`):**
   - Encapsulan toda la lógica de negocio y mutaciones de estado.
   - Decorados con `@transaction.atomic`.
   - Utilizan concurrencia pesimista (`select_for_update()`) para operaciones críticas de inventario, caja, pagos y suscripciones.
4. **Vistas / ViewSets (`apps/*/views/`):**
   - Heredan de `BaseViewSet` o `BaseReadOnlyViewSet` (`apps.core.views.base_viewset`).
   - El método `isolate_queryset()` aplica una política **Fail-Closed**: si un usuario con múltiples empresas activas no envía `X-Company-ID`, la petición es denegada (`PermissionDenied 403`), evitando cualquier mezcla accidental de datos.

---

## 3. Caché, Base de Datos (PgBouncer) y Concurrencia Multi-Worker

- **PostgreSQL + PgBouncer Transaction Pooler (`config/settings/base.py`):**
  - Configurado con `CONN_MAX_AGE=0`, `CONN_HEALTH_CHECKS=True` y `DISABLE_SERVER_SIDE_CURSORS=True` para compatibilidad segura con el pooler transaccional de Supabase (puerto `6543`).
  - Las mutaciones críticas en servicios (`InventoryService`, `SaleService`, `PurchaseService`, `PurchasePaymentService`, `CashSessionService`, `CashMovementService`, `InvoiceService`, `InvoiceTemplateService`, `FinancialMovementService`, `FinancialReconciliationService`, `FinancialTransferService`, `SaaSSubscriptionService`) usan `@transaction.atomic` y bloqueos pesimistas (`select_for_update()`).
- **Caché multi-worker (`config/settings/production.py`):**
  - Soporta `DatabaseCache` compartido en PostgreSQL mediante `USE_DATABASE_CACHE=True` (requiere `python manage.py createcachetable`), además de compatibilidad con `REDIS_URL` si está configurado o `LocMemCache` como respaldo en desarrollo/testing.
  - Invalidación versionada y prefijada por empresa (`company_info_{id}`, `invoice_default_template_{cid}_{type}`, `user_permissions_{uid}_{cid}`, `finance_dash_{cid}_v{ver}_...`), eliminando llamadas globales destructivas a `cache.clear()`.

---

## 4. Idempotencia HTTP Transaccional

- **Modelo y Servicio (`apps.core.models.IdempotencyKey`, `apps.core.services.IdempotencyService`):**
  - Clave única compuesta por `(company_scope, user, scope, idempotency_key)` con payload hash SHA-256 canónico (`request_method`, `request_path`, `company_scope`, `body`).
  - Integrado mediante `BaseResponseMixin.run_idempotent()` en endpoints críticos: ventas (`create`, `complete`, `cancel`, `quick-sale`), compras (`create`, `receive`, `complete`, `cancel`, `pay`), sesiones y movimientos de caja (`open`, `close`, `add_movement`), facturación (`create`, `issue`, `cancel`), inventario (`entry`, `exit`, `adjustment`) y tesorería (`FinancialMovement`, `FinancialTransfer` `create`/`reverse`/`cancel`).
  - Reintentos idénticos devuelven la respuesta original (`X-Idempotency-Replayed: true`) sin re-ejecutar mutaciones; payloads distintos bajo la misma clave retornan `409 IDEMPOTENCY_CONFLICT`; respuestas no exitosas liberan la clave `IN_PROGRESS` para reintento seguro.

---

## 5. Auditoría y Trazabilidad

- **`AuditMiddleware`:** Captura peticiones mutantes (`POST`, `PUT`, `PATCH`, `DELETE`), enmascara campos confidenciales (`password`, `token`, `secret`) y despacha la persistencia sin bloquear la respuesta HTTP.
- **`django-simple-history` y `/api/v1/history/` (`SystemHistoryViewSet`):**
  - Cobertura `HistoricalRecords` completa en usuarios, roles, membresías, empresas, parámetros (`GlobalParameter`, `CompanyParameter`), catálogo/contactos (`Category`, `Product`, `Customer`, `Supplier`), inventario, compras, ventas, facturación, caja, pagos, finanzas/tesorería y suscripciones (`Plan`, `Subscription`, `SubscriptionPayment`).
  - Las consultas en `SystemHistoryViewSet` aplican aislamiento estricto por `company_id` (y restringen `?model=plan` únicamente a superusuarios).

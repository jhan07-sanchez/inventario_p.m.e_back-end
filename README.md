# Backend ERP P.M.E. — Sistema SaaS Multi-Tenant

API REST empresarial multiempresa desarrollada con **Django 6.0.7**, **Django REST Framework 3.17.1**, **PostgreSQL (Supabase + PgBouncer)** y documentación **OpenAPI 3 (`drf-spectacular`)**.

---

## 1. Requisitos e Instalación Local

- Python 3.13 (compatible 3.10+)
- Entorno virtual `venv`

```bash
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
```

Ejecutar servidor local de desarrollo:

```bash
python manage.py runserver --settings=config.settings.development
```

Endpoints principales de sistema:
- Salud: `GET /health/` y `GET /api/v1/health/`
- Esquema OpenAPI / Swagger UI: `/api/v1/schema/`, `/api/v1/docs/`

---

## 2. Variables de Entorno Principales

Definidas en `.env.example`:

- **Núcleo Django:** `DJANGO_SETTINGS_MODULE`, `DEBUG`, `SECRET_KEY`, `APP_VERSION`
- **Base de Datos (PostgreSQL / Supabase):** `DATABASE_URL` o (`DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT`, `DB_SSLMODE`), `CONN_MAX_AGE=0`, `CONN_HEALTH_CHECKS=True`, `DISABLE_SERVER_SIDE_CURSORS=True`, `DB_CONNECT_TIMEOUT=10`
- **Caché:** `USE_DATABASE_CACHE` (recomendado con PgBouncer si no hay Redis: requiere `python manage.py createcachetable`), `REDIS_URL` (opcional)
- **Red y Seguridad:** `ALLOWED_HOSTS`, `CORS_ALLOWED_ORIGINS`, `CSRF_TRUSTED_ORIGINS`, `SECURE_SSL_REDIRECT`, `SECURE_HSTS_SECONDS`, `SECURE_HSTS_INCLUDE_SUBDOMAINS`, `SECURE_HSTS_PRELOAD`, `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE`, `USE_SECURE_PROXY`, `TRUST_X_FORWARDED_FOR`

### Variables de Entorno de Soporte y Suscripciones

Para configurar los canales de atención y renovación en las respuestas del API para empresas en modo lectura o sin suscripción activa (`SUBSCRIPTION_EXPIRED` y `SUBSCRIPTION_REQUIRED`):

| Variable | Tipo | Descripción | Ejemplo |
| :--- | :--- | :--- | :--- |
| `SUPPORT_WHATSAPP` | `string` | Número de WhatsApp para soporte/ventas (código de país sin signos ni espacios). Si está configurado, el backend genera enlaces prellenados `https://wa.me/{numero}?text=...`. Si está vacío, retorna `null`. | `573001234567` |
| `SUPPORT_EMAIL` | `string` | Correo electrónico de ventas/soporte para solicitudes de renovación. Si está configurado, el backend genera enlaces `mailto:{email}?subject=...`. Si está vacío, retorna `null`. | `ventas@inventariopme.com` |

Si ambas variables se encuentran vacías o no configuradas, el backend entrega `null` en ambos campos y el frontend muestra el mensaje estático *"Contacta a tu administrador para renovar."* sin botones externos.

---

## 3. Política de Migraciones Manuales y Despliegue (Render + Supabase)

- **Migraciones estrictamente manuales:** `build.sh` ejecuta `pip install -r requirements.txt` y `collectstatic --no-input`, y **no ejecuta `migrate` automáticamente**.
- Antes de aplicar cambios en base de datos, revise el estado del esquema:

```bash
python manage.py makemigrations --check --dry-run
python manage.py showmigrations
```

- **Nota de persistencia media en Render:** `config/settings/production.py` utiliza `django.core.files.storage.FileSystemStorage` para `STORAGES["default"]` (archivos subidos/logos en `MEDIA_ROOT`). En planes de Render con sistema de archivos efímero, monte un disco persistente en `MEDIA_ROOT` o configure un almacenamiento externo compatible para evitar pérdida de archivos tras redeploy.

---

## 4. Comandos de Verificación y QA

```bash
python manage.py check
python manage.py check --deploy --settings=config.settings.production
python manage.py makemigrations --check --dry-run
python manage.py spectacular --validate --file NUL
python manage.py test --settings=config.settings.testing
ruff check .
ruff format --check .
```

> Nota: Las pruebas de concurrencia real en PostgreSQL (`apps/core/tests/test_postgres_concurrency.py`) se omiten automáticamente cuando el motor de pruebas es `sqlite` en memoria.

- **Endpoints Comerciales y de Cartera (`apps.sales` / `apps.invoices`):**
  - Ciclo de ventas y caja: `POST /api/v1/sales/quick-sale/`, `POST /api/v1/sales/{id}/complete/`, `POST /api/v1/sales/{id}/cancel/` (requiere `reason >= 5` caracteres y `sales.cancel` si la venta está `COMPLETED`).
  - Cartera y recaudos: `GET /api/v1/sales/receivables/` (filtros `customer_id`, `overdue`, `financial_status`, `search`), `POST /api/v1/sales/{id}/pay/`, `GET /api/v1/sales/{id}/payments/`, `POST /api/v1/sales/{id}/payments/{payment_id}/reverse/`.
  - Consecutivos independientes por empresa (`CompanySequenceService`): `VTA-xxxxxx`, `FAC-xxxxxx`, `TCK-xxxxxx` (sin dependencia de migraciones nuevas).

Ver [ARCHITECTURE.md](file:///c:/Users/jhans/OneDrive/Desktop/inventario_p.m.e_back-end/ARCHITECTURE.md) y [SECURITY.md](file:///c:/Users/jhans/OneDrive/Desktop/inventario_p.m.e_back-end/SECURITY.md) para el detalle técnico completo.

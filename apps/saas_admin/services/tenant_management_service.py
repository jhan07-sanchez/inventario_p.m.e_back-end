from datetime import timedelta
from typing import Any, Optional, Union

from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import get_random_string
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from apps.company_info.models import CompanyInfo
from apps.core.exceptions import (
    BusinessException,
    InvalidTenantActionException,
    SubscriptionNotFoundException,
    TenantNotFoundException,
)
from apps.core.models.audit_log import AuditLog
from apps.saas_admin.dto.tenant_action_dto import TenantActionDto
from apps.subscriptions.models import Plan, Subscription

User = get_user_model()


class TenantManagementService:
    """
    Servicio encargado de la ejecución de operaciones administrativas sobre empresas (Tenants).
    Garantiza consistencia transaccional, validaciones de transiciones de estado y registro en auditoría.
    """

    @classmethod
    @transaction.atomic
    def suspend_company(
        cls,
        company_id: int,
        reason: str = "",
        actor_user=None,
    ) -> CompanyInfo:
        """
        Suspende una empresa activa impidiendo su operatividad en la plataforma SaaS.
        """
        try:
            company = CompanyInfo.objects.select_for_update().get(id_company=company_id)
        except CompanyInfo.DoesNotExist:
            raise TenantNotFoundException()

        if company.status == CompanyInfo.CompanyStatus.SUSPENDED:
            raise InvalidTenantActionException(
                "La empresa ya se encuentra en estado suspendido."
            )

        company.status = CompanyInfo.CompanyStatus.SUSPENDED
        company.save(update_fields=["status", "updated_at"])

        cls._log_administrative_action(
            actor_user=actor_user,
            company=company,
            action="SUSPEND_TENANT",
            reason=reason,
        )

        return company

    @classmethod
    @transaction.atomic
    def reactivate_company(
        cls,
        company_id: int,
        reason: str = "",
        actor_user=None,
    ) -> CompanyInfo:
        """
        Reactiva una empresa previamente suspendida restituyendo su estado operativo.
        """
        try:
            company = CompanyInfo.objects.select_for_update().get(id_company=company_id)
        except CompanyInfo.DoesNotExist:
            raise TenantNotFoundException()

        if company.status == CompanyInfo.CompanyStatus.ACTIVE:
            raise InvalidTenantActionException(
                "La empresa ya se encuentra en estado activo."
            )

        company.status = CompanyInfo.CompanyStatus.ACTIVE
        company.save(update_fields=["status", "updated_at"])

        cls._log_administrative_action(
            actor_user=actor_user,
            company=company,
            action="REACTIVATE_TENANT",
            reason=reason,
        )

        return company

    @classmethod
    @transaction.atomic
    def extend_trial(
        cls,
        company_id: int,
        extra_days: int,
        reason: str = "",
        actor_user=None,
    ) -> Subscription:
        """
        Extiende el período de prueba gratuita (Trial) de una empresa o reactiva una prueba vencida.
        """
        if extra_days <= 0:
            raise InvalidTenantActionException(
                "Los días de extensión deben ser un número positivo mayor a cero."
            )

        try:
            company = CompanyInfo.objects.get(id_company=company_id)
        except CompanyInfo.DoesNotExist:
            raise TenantNotFoundException()

        sub = (
            Subscription.objects.select_for_update()
            .filter(company=company, is_active=True)
            .order_by("-start_date")
            .first()
        )
        if not sub:
            raise SubscriptionNotFoundException(
                "La empresa no cuenta con una suscripción registrada."
            )

        now = timezone.now()
        base_date = sub.end_date if sub.end_date > now else now
        sub.end_date = base_date + timedelta(days=extra_days)

        # Si estaba expirada, reactivamos estado a TRIAL
        if sub.status in [Subscription.Status.EXPIRED, Subscription.Status.PAST_DUE]:
            sub.status = Subscription.Status.TRIAL

        sub.notes = f"{sub.notes}\n[SaaS Admin] Extensión de trial por {extra_days} días. Motivo: {reason}".strip()
        sub.save(update_fields=["end_date", "status", "notes", "updated_at"])

        # Si la empresa estaba suspendida por vencimiento de suscripción, reactivarla
        if company.status == CompanyInfo.CompanyStatus.SUSPENDED:
            company.status = CompanyInfo.CompanyStatus.ACTIVE
            company.save(update_fields=["status", "updated_at"])

        cls._log_administrative_action(
            actor_user=actor_user,
            company=company,
            action="EXTEND_TRIAL",
            reason=reason,
            details={"extra_days": extra_days, "new_end_date": str(sub.end_date)},
        )

        return sub

    @classmethod
    def execute_action(
        cls,
        company_id: int,
        dto: TenantActionDto,
        actor_user=None,
    ) -> Union[CompanyInfo, Subscription]:
        """
        Despachador centralizado de acciones administrativas basado en TenantActionDto.
        """
        action = dto.action.lower().strip()

        if action == "suspend":
            return cls.suspend_company(
                company_id=company_id, reason=dto.reason, actor_user=actor_user
            )
        elif action == "reactivate":
            return cls.reactivate_company(
                company_id=company_id, reason=dto.reason, actor_user=actor_user
            )
        elif action == "extend-trial":
            return cls.extend_trial(
                company_id=company_id,
                extra_days=dto.extra_days,
                reason=dto.reason,
                actor_user=actor_user,
            )
        else:
            raise InvalidTenantActionException(
                f"Acción administrativa no soportada: '{dto.action}'. Acciones válidas: 'suspend', 'reactivate', 'extend-trial'."
            )

    @staticmethod
    def _log_administrative_action(
        actor_user,
        company: CompanyInfo,
        action: str,
        reason: str,
        details: Optional[dict] = None,
    ) -> None:
        """
        Registra la acción administrativa de manera inmutable en el AuditLog de la plataforma.
        """
        payload = {
            "administrative_action": action,
            "reason": reason,
            "company_id": company.id_company,
            "company_business_name": company.business_name,
        }
        if details:
            payload["details"] = details

        try:
            AuditLog.objects.create(
                user=actor_user
                if getattr(actor_user, "is_authenticated", False)
                else None,
                company=company,
                method="POST",
                path=f"/api/v1/saas-admin/tenants/{company.id_company}/actions/",
                status_code=200,
                payload=payload,
            )
        except Exception:
            # Fallback silencioso para no romper la transacción si la auditoría falla
            pass

    @classmethod
    def _seed_default_invoice_templates(cls, company: CompanyInfo) -> None:
        """Crea plantillas documentales iniciales para Factura de Venta, Ticket POS y Compra."""
        from apps.invoices.models import InvoiceTemplate

        defaults = (
            {
                "name": "Factura de Venta Estándar",
                "document_type": InvoiceTemplate.DocumentType.SALE_INVOICE,
                "header_content": "<h2>{{company_name}}</h2><p>NIT: {{company_tax_id}} | Tel: {{company_phone}}</p><p>{{company_address}} - {{company_city}}</p>",
                "body_content": (
                    "<p><strong>Comprobante:</strong> {{document_number}} | <strong>Fecha:</strong> {{document_date}}</p>"
                    "<p><strong>Cliente:</strong> {{customer_name}} ({{customer_document}})</p>"
                    "<table><thead><tr><th>Producto</th><th>Cant.</th><th>Precio</th><th>Subtotal</th></tr></thead>"
                    "<tbody>{{#items}}<tr><td>{{item_name}}</td><td>{{item_quantity}}</td><td>{{item_price}}</td><td>{{item_subtotal}}</td></tr>{{/items}}</tbody></table>"
                    "<p><strong>Subtotal:</strong> {{subtotal}} | <strong>Impuesto:</strong> {{tax}} | <strong>Total:</strong> {{total}}</p>"
                ),
                "footer_content": "<p>{{company_receipt_footer}}</p><p>{{invoice_footer}}</p>",
                "is_default": True,
            },
            {
                "name": "Ticket POS Estándar",
                "document_type": InvoiceTemplate.DocumentType.POS_TICKET,
                "header_content": "<h3>{{company_name}}</h3><p>NIT: {{company_tax_id}}<br/>{{company_address}}</p>",
                "body_content": (
                    "<p>Ticket: {{document_number}} - {{document_date}}<br/>Cliente: {{customer_name}}</p>"
                    "<ul>{{#items}}<li>{{item_name}} x{{item_quantity}} = {{item_subtotal}}</li>{{/items}}</ul>"
                    "<p>Total: <strong>{{total}}</strong><br/>Pago: {{payment_method}} | Recibido: {{amount_received}} | Cambio: {{change_amount}}</p>"
                ),
                "footer_content": "<p>{{company_receipt_footer}}</p>",
                "is_default": True,
            },
            {
                "name": "Factura de Compra Estándar",
                "document_type": InvoiceTemplate.DocumentType.PURCHASE_INVOICE,
                "header_content": "<h2>{{company_name}}</h2><p>NIT: {{company_tax_id}}</p>",
                "body_content": (
                    "<p><strong>Documento Compra:</strong> {{document_number}} | {{document_date}}</p>"
                    "<table><thead><tr><th>Artículo</th><th>Cant.</th><th>Costo</th><th>Subtotal</th></tr></thead>"
                    "<tbody>{{#items}}<tr><td>{{item_name}}</td><td>{{item_quantity}}</td><td>{{item_price}}</td><td>{{item_subtotal}}</td></tr>{{/items}}</tbody></table>"
                    "<p><strong>Total Compra:</strong> {{total}}</p>"
                ),
                "footer_content": "<p>{{invoice_notes}}</p>",
                "is_default": True,
            },
        )
        for tpl in defaults:
            InvoiceTemplate.objects.create(company=company, is_active=True, **tpl)

    @classmethod
    @transaction.atomic
    def create_tenant(cls, data: dict[str, Any], actor_user=None) -> dict[str, Any]:
        """
        Aprovisionamiento atómico integral de una nueva empresa SaaS:
        1. Valida unicidad de empresa, usuario y plan activo.
        2. Crea el usuario propietario del tenant (strictamente is_staff=False, is_superuser=False).
        3. Crea CompanyInfo y su Rol Administrador empresarial con permisos ERP.
        4. Crea CompanyMembership(is_owner=True).
        5. Crea Subscription inicial según plan y duración.
        6. Siembra plantillas documentales iniciales.
        7. Registra auditoría sin exponer credenciales.
        """
        from apps.company_info.services.company_info_service import CompanyInfoService
        from apps.core.security.registry import SecurityRegistry
        from apps.core.security.services.permission_service import PermissionService
        from apps.subscriptions.services.company_entitlement_service import (
            CompanyEntitlementService,
        )
        from apps.users.models import CompanyMembership, Role

        tax_id = data["tax_id"].strip()
        if CompanyInfo.objects.filter(tax_id__iexact=tax_id).exists():
            raise BusinessException(
                "Ya existe una empresa registrada con el NIT indicado."
            )

        owner_username = data["owner_username"].strip()
        owner_email = data["owner_email"].strip().lower()
        owner_doc = data["owner_document_number"].strip()

        if User.objects.filter(username__iexact=owner_username).exists():
            raise BusinessException("El nombre de usuario del propietario ya existe.")
        if User.objects.filter(email__iexact=owner_email).exists():
            raise BusinessException("El correo del propietario ya existe.")
        if User.objects.filter(document_number=owner_doc).exists():
            raise BusinessException("El documento del propietario ya existe.")

        plan = Plan.objects.filter(id_plan=data["plan_id"], is_active=True).first()
        if not plan:
            raise BusinessException(
                "El plan comercial seleccionado no existe o está inactivo."
            )

        raw_password = (data.get("owner_password") or "").strip()
        activation_required = not bool(raw_password)
        effective_password = raw_password if raw_password else get_random_string(32)

        # Usuario del tenant: JAMÁS recibe privilegios is_staff o is_superuser
        owner_user = User.objects.create_user(
            username=owner_username,
            email=owner_email,
            password=effective_password,
            first_name=data["owner_first_name"].strip(),
            last_name=data["owner_last_name"].strip(),
            document_number=owner_doc,
            phone_number=(data.get("owner_phone") or "").strip(),
            is_staff=False,
            is_superuser=False,
            is_active=True,
        )

        company = CompanyInfo.objects.create(
            business_name=data["business_name"].strip(),
            trade_name=(data.get("trade_name") or "").strip(),
            tax_id=tax_id,
            phone=(data.get("phone") or "").strip(),
            mobile=(data.get("mobile") or "").strip(),
            email=data["email"].strip().lower(),
            website=(data.get("website") or "").strip(),
            address=(data.get("address") or "").strip(),
            city=(data.get("city") or "").strip(),
            state=(data.get("state") or "").strip(),
            country=(data.get("country") or "Colombia").strip(),
            receipt_footer=(data.get("receipt_footer") or "").strip(),
            owner_user=owner_user,
            status=CompanyInfo.CompanyStatus.ACTIVE,
            is_active=True,
        )

        # Rol empresarial aislado al nuevo tenant (sin permisos saas.*)
        erp_permissions = {
            code: True for code in SecurityRegistry.get_all_security_codes()
        }
        tenant_admin_role = Role.objects.create(
            company=company,
            role_name="Administrador Empresa",
            role_description=f"Administrador general de {company.business_name}",
            permissions=erp_permissions,
            is_active=True,
        )

        CompanyMembership.objects.create(
            user=owner_user,
            company=company,
            role=tenant_admin_role,
            is_owner=True,
            status=CompanyMembership.MembershipStatus.ACTIVE,
            is_active=True,
        )

        sub_status = data.get("subscription_status", Subscription.Status.TRIAL)
        default_days = 14 if sub_status == Subscription.Status.TRIAL else 30
        duration_days = int(data.get("duration_days") or default_days)
        now = timezone.now()

        subscription = Subscription.objects.create(
            company=company,
            plan=plan,
            status=sub_status,
            start_date=now,
            end_date=now + timedelta(days=duration_days),
            notes=(
                data.get("notes") or f"[SaaS Admin] Alta inicial con plan {plan.name}"
            ).strip(),
            is_active=True,
        )

        cls._seed_default_invoice_templates(company)

        def _after_commit():
            CompanyInfoService._invalidate_cache(company.id_company)
            CompanyEntitlementService.invalidate_company(company.id_company)
            PermissionService.invalidate_user_cache(
                owner_user.pk, company_id=company.id_company
            )

        transaction.on_commit(_after_commit)

        cls._log_administrative_action(
            actor_user=actor_user,
            company=company,
            action="CREATE_TENANT",
            reason=f"Alta comercial de empresa con plan {plan.code} ({sub_status})",
            details={
                "plan_code": plan.code,
                "subscription_status": sub_status,
                "duration_days": duration_days,
                "owner_user_id": owner_user.id_user,
                "owner_username": owner_user.username,
                "activation_required": activation_required,
            },
        )

        activation_info = {"activation_required": activation_required}
        if activation_required:
            activation_info["uidb64"] = urlsafe_base64_encode(
                force_bytes(owner_user.pk)
            )
            activation_info["token"] = default_token_generator.make_token(owner_user)

        return {
            "company": company,
            "owner": owner_user,
            "subscription": subscription,
            "owner_activation": activation_info,
        }

    @classmethod
    @transaction.atomic
    def update_tenant(
        cls, company_id: int, data: dict[str, Any], actor_user=None
    ) -> CompanyInfo:
        """
        Actualiza información general y fiscal de una empresa desde SaaS Admin.
        """
        from apps.company_info.services.company_info_service import CompanyInfoService

        try:
            company = CompanyInfo.objects.select_for_update().get(id_company=company_id)
        except CompanyInfo.DoesNotExist:
            raise TenantNotFoundException()

        if "tax_id" in data:
            new_tax_id = data["tax_id"].strip()
            if (
                CompanyInfo.objects.filter(tax_id__iexact=new_tax_id)
                .exclude(id_company=company_id)
                .exists()
            ):
                raise BusinessException(
                    "Ya existe otra empresa con el NIT proporcionado."
                )
            company.tax_id = new_tax_id

        updatable = (
            "business_name",
            "trade_name",
            "phone",
            "mobile",
            "email",
            "website",
            "address",
            "city",
            "state",
            "country",
            "receipt_footer",
        )
        changed = []
        for field in updatable:
            if field in data:
                val = data[field].strip()
                if field == "email":
                    val = val.lower()
                setattr(company, field, val)
                changed.append(field)

        if "tax_id" in data:
            changed.append("tax_id")

        if changed:
            changed.append("updated_at")
            company.save(update_fields=changed)

        transaction.on_commit(
            lambda: CompanyInfoService._invalidate_cache(company.id_company)
        )

        cls._log_administrative_action(
            actor_user=actor_user,
            company=company,
            action="UPDATE_TENANT",
            reason="Actualización administrativa de información de empresa",
            details={"updated_fields": [f for f in changed if f != "updated_at"]},
        )

        return company

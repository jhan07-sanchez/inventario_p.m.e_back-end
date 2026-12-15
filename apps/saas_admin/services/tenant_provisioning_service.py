import logging

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction

from apps.company_info.models import CompanyInfo
from apps.subscriptions.models import Plan, Subscription
from apps.users.models import CompanyMembership, Role

logger = logging.getLogger(__name__)
User = get_user_model()


class TenantProvisioningService:
    """
    Servicio encargado de aprovisionar (crear) una nueva empresa en el ecosistema SaaS.
    Garantiza atomicidad total: si algo falla, no se deja basura en la BD.
    """

    @classmethod
    @transaction.atomic
    def create_tenant(cls, validated_data: dict, created_by_user=None) -> CompanyInfo:
        """
        Ejecuta la creación de la Empresa, su Dueño, Membresía, Suscripción y Roles base.
        """
        try:
            # 1. Obtener el Plan
            plan = Plan.objects.get(id_plan=validated_data["plan_id"])

            # 2. Crear la Empresa
            company = CompanyInfo.objects.create(
                business_name=validated_data["business_name"],
                trade_name=validated_data.get("trade_name", ""),
                tax_id=validated_data["tax_id"],
                email=validated_data["email"],
                phone=validated_data.get("phone", ""),
                mobile=validated_data.get("mobile", ""),
                address=validated_data.get("address", ""),
                city=validated_data.get("city", ""),
                state=validated_data.get("state", ""),
                country=validated_data.get("country", "Colombia"),
                website=validated_data.get("website", ""),
                receipt_footer=validated_data.get(
                    "receipt_footer", "Gracias por su compra"
                ),
                status=CompanyInfo.CompanyStatus.ACTIVE,
            )

            # 3. Crear el Usuario Dueño (Owner)
            owner = User.objects.create_user(
                username=validated_data["owner_username"],
                email=validated_data["owner_email"],
                password=validated_data.get("owner_password") or "PME_Temporal2024!",
                first_name=validated_data["owner_first_name"],
                last_name=validated_data["owner_last_name"],
                document_number=validated_data["owner_document_number"],
                phone_number=validated_data.get("owner_phone", ""),
            )

            # Asignar dueño a la empresa
            company.owner_user = owner
            company.save(update_fields=["owner_user"])

            # 4. Crear el Rol de Administrador para esta empresa (si no existe)
            admin_role, _ = Role.objects.get_or_create(
                company=company,
                role_name="Administrador",
                defaults={
                    "role_description": "Rol con acceso total al sistema",
                    "permissions": {"all": True},
                },
            )

            # 5. Vincular Usuario y Empresa (Membresía)
            CompanyMembership.objects.create(
                user=owner,
                company=company,
                role=admin_role,
                is_owner=True,
                status=CompanyMembership.MembershipStatus.ACTIVE,
            )

            # 6. Crear la Suscripción
            status = validated_data.get(
                "subscription_status", Subscription.Status.TRIAL
            )
            duration = validated_data.get(
                "duration_days", 14 if status == Subscription.Status.TRIAL else 30
            )

            import datetime

            from django.utils import timezone

            Subscription.objects.create(
                company=company,
                plan=plan,
                status=status,
                start_date=timezone.now(),
                end_date=timezone.now() + datetime.timedelta(days=duration),
                notes=validated_data.get("notes", ""),
            )

            # 7. TODO: Inyectar configuraciones por defecto
            # Aquí puedes llamar a tu CompanyParameterService para crear los parámetros base
            # O crear la Caja Principal / Cuentas Financieras por defecto.

            logger.info(
                f"Tenant creado exitosamente: {company.business_name} (ID: {company.id_company}) por {created_by_user}"
            )
            return company

        except Exception as e:
            logger.error(f"Error aprovisionando tenant: {str(e)}")
            # Al estar dentro de @transaction.atomic, cualquier excepción hace ROLLBACK total
            raise ValidationError(
                f"Fallo al crear la empresa. Transacción revertida. Detalle: {str(e)}"
            )

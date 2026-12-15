from django.apps import apps
from django.db.models import Q
from rest_framework import status
from rest_framework.exceptions import PermissionDenied

from apps.core.docs.history_docs import history_list_schema
from apps.core.security import HasPermission
from apps.core.serializers.history_serializer import (
    ConfigurationAuditHistorySerializer,
    GenericHistorySerializer,
)
from apps.core.tenant import get_user_active_company_ids
from apps.core.views.base_viewset import BaseGenericViewSet
from apps.users.permissions import IsAuthenticatedAndActive


class SystemHistoryViewSet(BaseGenericViewSet):
    """
    Endpoint unificado para consultar el historial de auditoría de los modelos del ERP.
    Aísla estrictamente cada consulta al ámbito empresarial autorizado (Tenant Isolation).
    Uso: GET /api/v1/history/?model=user
    Uso con filtro de objeto: GET /api/v1/history/?model=user&object_id=1
    """

    permission_classes = [IsAuthenticatedAndActive, HasPermission("settings.view")]
    serializer_class = GenericHistorySerializer

    # Mapa de modelos permitidos para consulta histórica
    ALLOWED_MODELS = {
        "user": "users.User",
        "role": "users.Role",
        "userrole": "users.UserRole",
        "companymembership": "users.CompanyMembership",
        "company": "company_info.CompanyInfo",
        "companyinfo": "company_info.CompanyInfo",
        "parameter": "configuration.GlobalParameter",
        "globalparameter": "configuration.GlobalParameter",
        "companyparameter": "configuration.CompanyParameter",
        "customer": "customers.Customer",
        "supplier": "suppliers.Supplier",
        "category": "categories.Category",
        "product": "products.Product",
        "inventory": "inventory.Inventory",
        "inventorymovement": "inventory.InventoryMovement",
        "purchase": "purchases.Purchase",
        "purchasedetail": "purchases.PurchaseDetail",
        "sale": "sales.Sale",
        "saledetail": "sales.SaleDetail",
        "invoice": "invoices.Invoice",
        "invoiceitem": "invoices.InvoiceItem",
        "invoicetemplate": "invoices.InvoiceTemplate",
        "cashregister": "cash.CashRegister",
        "cashsession": "cash.CashSession",
        "cashmovement": "cash.CashMovement",
        "payment": "cash.Payment",
        "financialaccount": "finance.FinancialAccount",
        "financialcategory": "finance.FinancialCategory",
        "financialmovement": "finance.FinancialMovement",
        "financialtransfer": "finance.FinancialTransfer",
        "financialreconciliation": "finance.FinancialReconciliation",
        "plan": "subscriptions.Plan",
        "subscription": "subscriptions.Subscription",
        "subscriptionpayment": "subscriptions.SubscriptionPayment",
    }

    GLOBAL_ONLY_MODELS = frozenset({"parameter", "globalparameter"})

    @classmethod
    def _scope_history_queryset(
        cls,
        queryset,
        *,
        model_key: str,
        model,
        user,
        company_id: int | None,
        is_superuser: bool,
    ):
        if is_superuser and company_id is None:
            return queryset

        if model_key == "plan":
            return queryset if is_superuser else queryset.none()

        if company_id is None:
            if model_key == "user":
                return queryset.filter(id_user=user.pk)
            if model_key in ("company", "companyinfo"):
                return queryset.none()
            return queryset.none()

        # Contexto empresarial activo autorizado
        from apps.users.models import CompanyMembership

        if model_key == "user":
            member_ids = CompanyMembership.all_objects.filter(
                company_id=company_id
            ).values("user_id")
            return queryset.filter(id_user__in=member_ids)

        if model_key == "role":
            return queryset.filter(company_id=company_id)

        if model_key == "userrole":
            member_ids = CompanyMembership.all_objects.filter(
                company_id=company_id
            ).values("user_id")
            return queryset.filter(user_id__in=member_ids)

        if model_key in ("company", "companyinfo"):
            return queryset.filter(id_company=company_id)

        # Modelos con campo directo company_id en la tabla histórica
        field_names = {f.name for f in model._meta.fields}
        if "company" in field_names or "company_id" in field_names:
            return queryset.filter(company_id=company_id)

        # Modelos con relación indirecta hacia CompanyInfo
        if model_key == "inventory":
            from apps.products.models import Product

            return queryset.filter(
                product_id__in=Product.all_objects.filter(company_id=company_id).values(
                    "pk"
                )
            )
        if model_key == "inventorymovement":
            from apps.inventory.models import Inventory

            return queryset.filter(
                inventory_id__in=Inventory.all_objects.filter(
                    product__company_id=company_id
                ).values("pk")
            )
        if model_key == "saledetail":
            from apps.sales.models import Sale

            return queryset.filter(
                sale_id__in=Sale.all_objects.filter(company_id=company_id).values("pk")
            )
        if model_key == "purchasedetail":
            from apps.purchases.models import Purchase

            return queryset.filter(
                purchase_id__in=Purchase.all_objects.filter(
                    company_id=company_id
                ).values("pk")
            )
        if model_key == "invoiceitem":
            from apps.invoices.models import Invoice

            return queryset.filter(
                invoice_id__in=Invoice.all_objects.filter(company_id=company_id).values(
                    "pk"
                )
            )
        if model_key == "cashmovement":
            from apps.cash.models import CashSession

            return queryset.filter(
                cash_session_id__in=CashSession.all_objects.filter(
                    company_id=company_id
                ).values("pk")
            )
        if model_key == "payment":
            from apps.cash.models import CashMovement
            from apps.purchases.models import Purchase
            from apps.sales.models import Sale

            sale_ids = Sale.all_objects.filter(company_id=company_id).values("pk")
            purchase_ids = Purchase.all_objects.filter(company_id=company_id).values(
                "pk"
            )
            cash_pay_ids = CashMovement.all_objects.filter(
                cash_session__company_id=company_id,
                payment_id__isnull=False,
            ).values("payment_id")
            return queryset.filter(
                Q(sale_id__in=sale_ids)
                | Q(purchase_id__in=purchase_ids)
                | Q(id_payment__in=cash_pay_ids)
            )
        if model_key in ("financialmovement", "financialreconciliation"):
            from apps.finance.models import FinancialAccount

            return queryset.filter(
                account_id__in=FinancialAccount.all_objects.filter(
                    company_id=company_id
                ).values("pk")
            )
        if model_key == "financialtransfer":
            from apps.finance.models import FinancialAccount

            acc_ids = FinancialAccount.all_objects.filter(company_id=company_id).values(
                "pk"
            )
            return queryset.filter(
                Q(source_account_id__in=acc_ids) | Q(destination_account_id__in=acc_ids)
            )
        if model_key == "subscriptionpayment":
            from apps.subscriptions.models import Subscription

            sub_ids = Subscription.all_objects.filter(company_id=company_id).values(
                "pk"
            )
            return queryset.filter(subscription_id__in=sub_ids)

        return queryset.none()

    @history_list_schema
    def list(self, request, *args, **kwargs):
        model_name = request.query_params.get("model", "").strip().lower()

        # 1. Validar parámetro obligatorio
        if not model_name:
            return self.error_response(
                message="Debe especificar el parámetro 'model' (ej. ?model=user).",
                code="VALIDATION_ERROR",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        # 2. Validar que el modelo pertenezca a la lista blanca permitida
        if model_name not in self.ALLOWED_MODELS:
            return self.error_response(
                message=f"El modelo '{model_name}' no está configurado para auditoría.",
                code="NOT_FOUND",
                status_code=status.HTTP_404_NOT_FOUND,
            )

        is_superuser = bool(getattr(request.user, "is_superuser", False))
        company_id = self.get_company_id(request)
        if not is_superuser and company_id is None:
            active_cids = get_user_active_company_ids(request.user)
            if len(active_cids) > 1:
                raise PermissionDenied(
                    "Se requiere especificar la empresa activa mediante el encabezado X-Company-ID."
                )

        # 3. Delegación transparente para auditoría de parámetros (ConfigurationAudit)
        if model_name in self.GLOBAL_ONLY_MODELS:
            from apps.configuration.models import ConfigurationAudit

            audit_qs = (
                ConfigurationAudit.objects.all()
                .select_related("user", "parameter", "company")
                .order_by("-created_at")
            )
            if is_superuser and company_id is None:
                pass
            elif company_id is not None:
                audit_qs = audit_qs.filter(company_id=company_id)
            else:
                # Usuario legado sin membresía: solo auditorías globales creadas por él o sin empresa
                audit_qs = audit_qs.filter(company__isnull=True, user=request.user)

            object_id = request.query_params.get("object_id")
            if object_id:
                audit_qs = audit_qs.filter(parameter_id=object_id)

            page = self.paginate_queryset(audit_qs)
            if page is not None:
                serializer = ConfigurationAuditHistorySerializer(page, many=True)
                return self.get_paginated_response(serializer.data)

            serializer = ConfigurationAuditHistorySerializer(audit_qs, many=True)
            return self.success_response(
                message="Historial obtenido correctamente.",
                code="HISTORY_FETCHED",
                data=serializer.data,
            )

        # 4. Resolver el modelo de simple_history dinámicamente
        app_label, model_class_name = self.ALLOWED_MODELS[model_name].split(".")
        model = apps.get_model(app_label, model_class_name)

        # 5. Verificar que tenga historial activo
        if not hasattr(model, "history"):
            return self.error_response(
                message="El modelo solicitado no tiene historial habilitado.",
                code="VALIDATION_ERROR",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        # 6. Consultar historial optimizado y aislado por tenant
        queryset = (
            model.history.all().select_related("history_user").order_by("-history_date")
        )
        queryset = self._scope_history_queryset(
            queryset,
            model_key=model_name,
            model=model,
            user=request.user,
            company_id=company_id,
            is_superuser=is_superuser,
        )

        # 7. Filtro opcional por ID de objeto (dinámico según la PK real del modelo)
        object_id = request.query_params.get("object_id")
        if object_id:
            original_pk = model._meta.pk.name
            queryset = queryset.filter(**{original_pk: object_id})

        # 8. Paginación y respuesta estandarizada
        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)

        serializer = self.get_serializer(queryset, many=True)
        return self.success_response(
            message="Historial obtenido correctamente.",
            code="HISTORY_FETCHED",
            data=serializer.data,
        )

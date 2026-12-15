import logging
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction

from apps.core.security.services.dashboard_metrics_service import (
    DashboardMetricsService,
)
from apps.core.services.base_service import BaseService
from apps.core.tenant import ensure_belongs_to_company
from apps.inventory.models import Inventory
from apps.inventory.models.inventory_movement import InventoryMovement

logger = logging.getLogger(__name__)


class InventoryService(BaseService[Inventory]):
    """
    Servicio encargado de la lógica de negocio del inventario.

    Centraliza la creación del inventario, actualización de
    configuraciones de stock y movimientos de existencias.
    """

    def __init__(self):
        super().__init__(Inventory)

    @staticmethod
    @transaction.atomic
    def create_inventory(
        data: dict,
        company_id: int | None = None,
    ) -> Inventory:
        """
        Crea el registro de inventario de un producto.
        """

        product = data.get("product")

        if product is None:
            raise ValidationError("El producto es obligatorio.")

        if company_id is not None:
            ensure_belongs_to_company(product, company_id, label="El producto")

        if Inventory.objects.filter(product=product).exists():
            raise ValidationError("El producto ya tiene un registro de inventario.")

        create_data = dict(data)
        resolved_company_id = company_id or getattr(product, "company_id", None)
        if create_data.get("minimum_stock") is None:
            from apps.configuration.services.company_parameter_service import (
                CompanyParameterService,
            )

            default_min_stock = CompanyParameterService.get_typed_value(
                "MIN_STOCK_ALERT",
                company_id=resolved_company_id,
                default=5,
            )
            min_stock_val = Decimal(str(default_min_stock or 0))
            max_stock_val = create_data.get("maximum_stock")
            if max_stock_val is not None and min_stock_val > Decimal(
                str(max_stock_val)
            ):
                min_stock_val = Decimal(str(max_stock_val))
            create_data["minimum_stock"] = min_stock_val

        instance = InventoryService().create(**create_data)
        DashboardMetricsService.invalidate_inventory_cache(
            company_id=getattr(product, "company_id", None)
        )
        return instance

    @staticmethod
    @transaction.atomic
    def update_inventory(
        inventory: Inventory,
        data: dict,
    ) -> Inventory:
        """
        Actualiza la configuración del inventario.

        El stock actual no se modifica mediante este método.
        """

        data.pop("current_stock", None)

        instance = InventoryService().update(
            inventory,
            **data,
        )
        DashboardMetricsService.invalidate_inventory_cache(
            company_id=getattr(getattr(inventory, "product", None), "company_id", None)
        )
        return instance

    @staticmethod
    @transaction.atomic
    def update_thresholds(
        inventory: Inventory,
        data: dict,
    ) -> Inventory:
        """
        Actualiza los umbrales de stock mínimo y máximo.
        """
        instance = InventoryService().update(
            inventory,
            **data,
        )
        DashboardMetricsService.invalidate_inventory_cache(
            company_id=getattr(getattr(inventory, "product", None), "company_id", None)
        )
        return instance

    @staticmethod
    @transaction.atomic
    def register_entry(
        inventory: Inventory,
        data: dict,
        user=None,
    ) -> InventoryMovement:
        """
        Incrementa el stock y registra un movimiento de entrada.
        """

        quantity = data.get("quantity")
        reference = data.get("reference", None)
        notes = data.get("notes", None)
        supplier_id = data.get("supplier_id", None)

        if quantity <= Decimal("0.00"):
            raise ValidationError("La cantidad de entrada debe ser mayor que cero.")

        # Resolver el proveedor si se proporcionó
        supplier = None
        if supplier_id:
            from apps.suppliers.models import Supplier

            supplier_qs = Supplier.objects.filter(pk=supplier_id, is_active=True)
            prod_company_id = getattr(
                getattr(inventory, "product", None), "company_id", None
            )
            if prod_company_id:
                supplier_qs = supplier_qs.filter(company_id=prod_company_id)
            supplier = supplier_qs.first()
            if not supplier:
                raise ValidationError(
                    "El proveedor seleccionado no existe o está inactivo."
                )

        inventory_locked = (
            Inventory.objects.select_for_update()
            .select_related("product")
            .get(pk=inventory.pk)
        )

        previous_stock = inventory_locked.current_stock
        new_stock = previous_stock + quantity

        inventory_locked.current_stock = new_stock
        inventory_locked.save(
            update_fields=[
                "current_stock",
                "updated_at",
            ]
        )

        movement_user = (
            user if user and getattr(user, "is_authenticated", False) else None
        )

        movement = InventoryMovement.objects.create(
            inventory=inventory_locked,
            movement_type=InventoryMovement.MovementType.ENTRY,
            quantity=quantity,
            previous_stock=previous_stock,
            new_stock=new_stock,
            reference=reference,
            notes=notes,
            supplier=supplier,
            user=movement_user,
        )

        DashboardMetricsService.invalidate_inventory_cache(
            company_id=getattr(
                getattr(inventory_locked, "product", None), "company_id", None
            )
        )

        InventoryService._check_and_notify_stock(inventory_locked)

        return movement

    @staticmethod
    @transaction.atomic
    def register_exit(
        inventory: Inventory,
        data: dict,
        user=None,
    ) -> InventoryMovement:
        """
        Disminuye el stock y registra un movimiento de salida.

        Consulta la configuración empresarial ``ALLOW_NEGATIVE_STOCK``
        para determinar si se permite que el stock resultante sea negativo.
        Si la empresa no ha personalizado este parámetro, se utiliza el
        valor global o el predeterminado del catálogo (``False``).
        """

        quantity = data.get("quantity")
        reference = data.get("reference", None)
        notes = data.get("notes", None)

        if quantity <= Decimal("0.00"):
            raise ValidationError("La cantidad de salida debe ser mayor que cero.")

        inventory_locked = (
            Inventory.objects.select_for_update()
            .select_related("product")
            .get(pk=inventory.pk)
        )

        previous_stock = inventory_locked.current_stock

        # Resolver la política de stock negativo desde la configuración de la empresa
        company_id = getattr(
            getattr(inventory_locked, "product", None), "company_id", None
        )
        if not company_id:
            from apps.core.context import get_current_company_id

            company_id = get_current_company_id()

        from apps.configuration.services.company_parameter_service import (
            CompanyParameterService,
        )

        inv_settings = CompanyParameterService.get_company_settings_bundle(
            company_id,
            ("ALLOW_NEGATIVE_STOCK", "STOCK_VALIDATION_ENABLED"),
        )
        allow_negative = bool(inv_settings.get("ALLOW_NEGATIVE_STOCK", False))
        stock_validation_enabled = bool(
            inv_settings.get("STOCK_VALIDATION_ENABLED", True)
        )

        if (
            stock_validation_enabled
            and not allow_negative
            and quantity > previous_stock
        ):
            raise ValidationError("No hay suficiente stock disponible.")

        new_stock = previous_stock - quantity

        inventory_locked.current_stock = new_stock
        inventory_locked.save(
            update_fields=[
                "current_stock",
                "updated_at",
            ]
        )

        movement_user = (
            user if user and getattr(user, "is_authenticated", False) else None
        )

        movement = InventoryMovement.objects.create(
            inventory=inventory_locked,
            movement_type=InventoryMovement.MovementType.EXIT,
            quantity=quantity,
            previous_stock=previous_stock,
            new_stock=new_stock,
            reference=reference,
            notes=notes,
            user=movement_user,
        )

        DashboardMetricsService.invalidate_inventory_cache(
            company_id=getattr(
                getattr(inventory_locked, "product", None), "company_id", None
            )
        )

        InventoryService._check_and_notify_stock(inventory_locked)

        return movement

    @staticmethod
    @transaction.atomic
    def register_adjustment(
        inventory: Inventory,
        data: dict,
        user=None,
    ) -> InventoryMovement:
        """
        Ajusta manualmente el stock y registra un movimiento.

        Consulta la configuración empresarial ``ALLOW_NEGATIVE_STOCK``
        para determinar si se permite establecer un stock negativo
        mediante ajuste manual.
        """

        new_stock = data.get("new_stock")
        reference = data.get("reference", None)
        notes = data.get("notes", None)

        inventory_locked = (
            Inventory.objects.select_for_update()
            .select_related("product")
            .get(pk=inventory.pk)
        )

        # Resolver la política de stock negativo desde la configuración de la empresa
        company_id = getattr(
            getattr(inventory_locked, "product", None), "company_id", None
        )
        if not company_id:
            from apps.core.context import get_current_company_id

            company_id = get_current_company_id()

        from apps.configuration.services.company_parameter_service import (
            CompanyParameterService,
        )

        allow_negative = CompanyParameterService.get_typed_value(
            "ALLOW_NEGATIVE_STOCK",
            company_id=company_id,
            default=False,
        )

        if not allow_negative and new_stock < Decimal("0.00"):
            raise ValidationError("El nuevo stock no puede ser negativo.")

        previous_stock = inventory_locked.current_stock

        if new_stock == previous_stock:
            raise ValidationError("El nuevo stock debe ser diferente al stock actual.")

        quantity = abs(new_stock - previous_stock)

        inventory_locked.current_stock = new_stock
        inventory_locked.save(
            update_fields=[
                "current_stock",
                "updated_at",
            ]
        )

        movement_user = (
            user if user and getattr(user, "is_authenticated", False) else None
        )

        movement = InventoryMovement.objects.create(
            inventory=inventory_locked,
            movement_type=(InventoryMovement.MovementType.ADJUSTMENT),
            quantity=quantity,
            previous_stock=previous_stock,
            new_stock=new_stock,
            reference=reference,
            notes=notes,
            user=movement_user,
        )

        DashboardMetricsService.invalidate_inventory_cache(
            company_id=getattr(
                getattr(inventory_locked, "product", None), "company_id", None
            )
        )

        InventoryService._check_and_notify_stock(inventory_locked)

        return movement

    @staticmethod
    @transaction.atomic
    def deactivate_inventory(
        inventory: Inventory,
    ) -> None:
        """
        Desactiva lógicamente un registro de inventario.
        """

        if not inventory.is_active:
            raise ValidationError("El inventario ya se encuentra desactivado.")

        InventoryService().delete(inventory)
        DashboardMetricsService.invalidate_inventory_cache(
            company_id=getattr(getattr(inventory, "product", None), "company_id", None)
        )

    @staticmethod
    @transaction.atomic
    def restore_inventory(
        inventory: Inventory,
    ) -> Inventory:
        """
        Restaura un registro de inventario desactivado.
        """

        if inventory.is_active:
            return inventory

        instance = InventoryService().restore(inventory)
        DashboardMetricsService.invalidate_inventory_cache(
            company_id=getattr(getattr(inventory, "product", None), "company_id", None)
        )
        return instance

    @staticmethod
    def _check_and_notify_stock(inventory_locked: Inventory) -> None:
        """
        Evalúa umbrales de stock mínimo y emite alertas al módulo de notificaciones.

        Consulta la configuración empresarial ``LOW_STOCK_ALERT_ENABLED``
        para determinar si las alertas de stock bajo están habilitadas.
        Ejecución segura desacoplada.
        """
        try:
            prod = getattr(inventory_locked, "product", None)
            comp_id = getattr(prod, "company_id", None)
            if not comp_id:
                return

            # Verificar si las alertas de stock bajo están habilitadas para esta empresa
            from apps.configuration.services.company_parameter_service import (
                CompanyParameterService,
            )

            alerts_enabled = CompanyParameterService.get_typed_value(
                "LOW_STOCK_ALERT_ENABLED",
                company_id=comp_id,
                default=True,
            )
            if not alerts_enabled:
                return

            from apps.notifications.services import NotificationService

            prod_name = getattr(prod, "name", None) or getattr(
                prod, "product_name", f"Producto #{inventory_locked.pk}"
            )
            if not isinstance(prod_name, str):
                prod_name = f"Producto #{inventory_locked.pk}"
            raw_min_stock = getattr(inventory_locked, "minimum_stock", None)
            min_stock = (
                raw_min_stock
                if isinstance(raw_min_stock, Decimal)
                else Decimal(str(raw_min_stock))
                if isinstance(raw_min_stock, (int, float))
                else Decimal("0.00")
            )
            current = inventory_locked.current_stock

            if current <= Decimal("0.00"):
                NotificationService().notify_inventory_stock_exhausted(
                    product_name=prod_name,
                    company_id=comp_id,
                    origin_id=str(inventory_locked.pk),
                )
            elif current <= min_stock:
                NotificationService().notify_inventory_stock_low(
                    product_name=prod_name,
                    current_stock=float(current),
                    min_stock=float(min_stock),
                    company_id=comp_id,
                    origin_id=str(inventory_locked.pk),
                )
        except Exception:
            logger.warning(
                "Error al evaluar o notificar umbral de stock para inventario #%s.",
                getattr(inventory_locked, "pk", "?"),
                exc_info=True,
            )

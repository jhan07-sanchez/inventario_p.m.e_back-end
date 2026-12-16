from django.urls import include, path
from rest_framework.routers import DefaultRouter

from apps.inventory.views.inventory_movement_viewset import InventoryMovementViewSet
from apps.inventory.views.inventory_viewset import InventoryViewSet

router = DefaultRouter()

router.register(
    r"inventory",
    InventoryViewSet,
    basename="inventory",
)

router.register(
    r"inventory-movements",
    InventoryMovementViewSet,
    basename="inventory-movements",
)

urlpatterns = [
    path(
        "inventory/movements/",
        InventoryMovementViewSet.as_view({"get": "list"}),
        name="inventory-kardex-list",
    ),
    path(
        "inventory/movements/<int:pk>/",
        InventoryMovementViewSet.as_view({"get": "retrieve"}),
        name="inventory-kardex-detail",
    ),
    path("", include(router.urls)),
]

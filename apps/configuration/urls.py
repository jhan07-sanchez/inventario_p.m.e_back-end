from django.urls import include, path
from rest_framework.routers import DefaultRouter

from apps.configuration.views import (
    CompanyParameterViewSet,
    ConfigurationAuditViewSet,
    GlobalParameterViewSet,
    SoftwareVersionViewSet,
)

router = DefaultRouter()
router.register(r"parameters", GlobalParameterViewSet, basename="global-parameters")
router.register(
    r"company-parameters",
    CompanyParameterViewSet,
    basename="company-parameters",
)
router.register(r"audits", ConfigurationAuditViewSet, basename="configuration-audits")
router.register(r"versions", SoftwareVersionViewSet, basename="software-versions")

urlpatterns = [
    path("", include(router.urls)),
]

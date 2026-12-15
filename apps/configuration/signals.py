from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from apps.configuration.models import CompanyParameter, GlobalParameter
from apps.configuration.services.configuration_cache_service import (
    ConfigurationCacheService,
)


@receiver(post_save, sender=CompanyParameter)
def invalidate_company_parameter_cache_on_save(sender, instance, **kwargs):
    """Garantiza consistencia de caché incluso si se modifica CompanyParameter vía ORM o Admin."""
    if instance.company_id and instance.key:
        ConfigurationCacheService.invalidate_company_parameter(
            instance.company_id, instance.key
        )


@receiver(post_delete, sender=CompanyParameter)
def invalidate_company_parameter_cache_on_delete(sender, instance, **kwargs):
    """Invalida caché al eliminar físicamente un CompanyParameter."""
    if instance.company_id and instance.key:
        ConfigurationCacheService.invalidate_company_parameter(
            instance.company_id, instance.key
        )


@receiver(post_save, sender=GlobalParameter)
def invalidate_global_parameter_cache_on_save(sender, instance, **kwargs):
    """Garantiza consistencia de caché incluso si se modifica GlobalParameter vía ORM o Admin."""
    if instance.key:
        ConfigurationCacheService.invalidate_global_parameter(instance.key)


@receiver(post_delete, sender=GlobalParameter)
def invalidate_global_parameter_cache_on_delete(sender, instance, **kwargs):
    """Invalida caché al eliminar físicamente un GlobalParameter."""
    if instance.key:
        ConfigurationCacheService.invalidate_global_parameter(instance.key)

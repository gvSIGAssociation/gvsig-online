# -*- coding: utf-8 -*-
import logging

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from gvsigol_core.models import Project

from .models import OWN_DATA_TYPES, Provider

logger = logging.getLogger('gvsigol')


@receiver(post_save, sender=Project, dispatch_uid='geocoding_include_new_projects')
def include_new_project(sender, instance, created, raw=False, **kwargs):
    """Asigna al proyecto nuevo los proveedores marcados para ello, se cree desde donde se cree."""
    if not created or raw:
        return
    try:
        with transaction.atomic():
            for provider in Provider.objects.filter(include_new_projects=True).exclude(type__in=OWN_DATA_TYPES):
                provider.projects.add(instance.pk)
    except Exception:  # no impide crear el proyecto
        logger.exception('geocoding: no se pueden asignar proveedores al proyecto %s', instance.pk)

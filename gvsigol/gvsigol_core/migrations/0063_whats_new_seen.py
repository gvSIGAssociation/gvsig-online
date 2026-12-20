# -*- coding: utf-8 -*-
"""
Novedades de la versión vistas por cada usuario (ver gvsigol_core/whats_new.py).

Una fila por usuario y novedad. Solo crea una tabla: reversible y sin datos que migrar.
"""

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('gvsigol_core', '0062_listed_public_pages'),
    ]

    operations = [
        migrations.CreateModel(
            name='WhatsNewSeen',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('item_id', models.CharField(max_length=100)),
                ('seen_at', models.DateTimeField(auto_now_add=True)),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE,
                                           related_name='whats_new_seen', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'unique_together': {('user', 'item_id')},
            },
        ),
    ]

# -*- coding: utf-8 -*-
"""Tipo de conexión «API con clave» (servicio REST con una clave en una cabecera). Solo cambian las opciones."""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('gvsigol_services', '0111_layer_update_interval_default'),
    ]

    operations = [
        migrations.AlterField(
            model_name='connection',
            name='type',
            field=models.CharField(
                choices=[
                    ('PostGIS', 'PostgreSQL/PostGIS'),
                    ('Oracle', 'Oracle'),
                    ('SQLServer', 'SQL Server'),
                    ('indenova', 'InDenova'),
                    ('segex', 'SEGEX'),
                    ('sharepoint', 'SharePoint'),
                    ('padron-atm', 'Padrón ATM'),
                    ('sgarexws', 'SgaRexWS'),
                    ('gestiona', 'Gestiona'),
                    ('api-key', 'API con clave'),
                ],
                default='PostGIS',
                max_length=50,
            ),
        ),
    ]

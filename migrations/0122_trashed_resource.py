# -*- coding: utf-8 -*-
"""
Papelera de la base de datos: tablas y vistas de los almacenes de gvSIG Online que se
mueven al esquema gvsigol_trash en vez de borrarse (al borrar una capa o desde
«Recursos sin publicar» del almacén). Ver gvsigol_services.db_trash.
"""
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('gvsigol_services', '0121_history_resources'),
    ]

    operations = [
        migrations.CreateModel(
            name='TrashedResource',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('schema', models.CharField(max_length=63)),
                ('name', models.CharField(max_length=63)),
                ('kind', models.CharField(choices=[('table', 'table'), ('view', 'view'), ('matview', 'matview')], default='table', max_length=10)),
                ('trash_name', models.CharField(max_length=63, unique=True)),
                ('history_trash_name', models.CharField(blank=True, max_length=63, null=True)),
                ('layer_title', models.CharField(blank=True, max_length=500, null=True)),
                ('trashed_by', models.CharField(max_length=150)),
                ('trashed_at', models.DateTimeField(auto_now_add=True)),
                ('datastore', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to='gvsigol_services.Datastore')),
            ],
            options={
                'ordering': ['-trashed_at'],
            },
        ),
    ]

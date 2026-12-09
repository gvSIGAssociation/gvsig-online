# Escrita a mano en el formato de Django 2.2 (compatible con Django 2.x y 4.x).
#
# - Style.options: configuración propia del tipo de estilo (JSON en texto). Los estilos
#   existentes quedan con NULL y no cambian.
# - Nuevo tipo 'AG' (agrupación por áreas, ver area_aggregation.py).

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('gvsigol_symbology', '0013_geometry_symbolizer_options'),
    ]

    operations = [
        migrations.AddField(
            model_name='style',
            name='options',
            field=models.TextField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name='style',
            name='type',
            field=models.CharField(choices=[('US', 'Unique symbol'), ('UV', 'Unique values'), ('IN', 'Intervals'), ('EX', 'Expressions'), ('CP', 'Clustered Points'), ('CT', 'Color table'), ('CH', 'Graphics'), ('AG', 'Area aggregation')], default='US', max_length=2),
        ),
    ]

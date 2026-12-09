# Escrita a mano en el formato de Django 2.2 (compatible con Django 2.x y 4.x).
#
# Nuevo tipo 'MS' (coropletas multiescala, ver multiscale.py). Solo cambian las opciones del campo.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('gvsigol_symbology', '0014_style_options_area_aggregation'),
    ]

    operations = [
        migrations.AlterField(
            model_name='style',
            name='type',
            field=models.CharField(choices=[('US', 'Unique symbol'), ('UV', 'Unique values'), ('IN', 'Intervals'), ('EX', 'Expressions'), ('CP', 'Clustered Points'), ('CT', 'Color table'), ('CH', 'Graphics'), ('AG', 'Area aggregation'), ('MS', 'Multiscale choropleth')], default='US', max_length=2),
        ),
    ]

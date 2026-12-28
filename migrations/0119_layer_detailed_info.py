from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    """Ficha guiada de la información detallada y «desactivada» por defecto en las capas nuevas.

    - Tabla nueva, uno a uno con la capa: la tabla de capas no cambia (hay migraciones de datos
      anteriores que consultan Layer con el modelo real y fallarían con una columna nueva).
    - El nuevo valor por defecto de detailed_info_enabled solo afecta a las capas que se creen;
      no cambia ninguna capa existente ni la base de datos.
    """

    dependencies = [
        ('gvsigol_services', '0118_history_untracked_columns'),
    ]

    operations = [
        migrations.CreateModel(
            name='LayerDetailedInfo',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('data', models.TextField()),
                ('updated', models.DateTimeField(auto_now=True)),
                ('layer', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE,
                                               related_name='detailed_info_sheet', to='gvsigol_services.layer')),
            ],
        ),
        migrations.AlterField(
            model_name='layer',
            name='detailed_info_enabled',
            field=models.BooleanField(default=False),
        ),
    ]

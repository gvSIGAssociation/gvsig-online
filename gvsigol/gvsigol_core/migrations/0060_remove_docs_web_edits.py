# Los manuales ya no se editan desde la web (centro de documentación, decisión T31): se borran las
# tablas de las ediciones, su historial y las imágenes subidas que añadió 0056_docs_web_edits.
# Los ficheros subidos (MEDIA_ROOT/restricted/docs/<app>/) no se borran; la caché de PDF
# (MEDIA_ROOT/restricted/docs/_pdf) se sigue usando.

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('gvsigol_core', '0059_project_hidden_drawer_tabs'),
    ]

    operations = [
        migrations.DeleteModel(name='DocPageRevision'),
        migrations.DeleteModel(name='DocPageEdit'),
        migrations.DeleteModel(name='DocAsset'),
    ]

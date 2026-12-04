from django.db import migrations

try:
    from django.db.models import JSONField
except ImportError:
    from django_jsonfield_backport.models import JSONField


class Migration(migrations.Migration):

    dependencies = [
        ('gvsigol_services', '0109_downloadcliplayer'),
    ]

    operations = [
        migrations.AddField(
            model_name='downloadcliplayer',
            name='filter_fields',
            field=JSONField(blank=True, default=list),
        ),
    ]

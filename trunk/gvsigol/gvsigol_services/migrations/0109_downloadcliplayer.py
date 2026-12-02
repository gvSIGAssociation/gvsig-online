from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('gvsigol_services', '0108_add_gestiona_connection_type'),
    ]

    operations = [
        migrations.CreateModel(
            name='DownloadClipLayer',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('label', models.CharField(blank=True, max_length=150, null=True)),
                ('order', models.IntegerField(default=100)),
                ('active', models.BooleanField(default=True)),
                ('layer', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='download_clip_entries', to='gvsigol_services.layer')),
            ],
            options={
                'ordering': ['order', 'id'],
            },
        ),
        migrations.AddConstraint(
            model_name='downloadcliplayer',
            constraint=models.UniqueConstraint(fields=('layer',), name='unique_download_clip_layer'),
        ),
    ]

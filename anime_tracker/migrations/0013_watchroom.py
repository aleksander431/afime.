import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("anime_tracker", "0012_progressstate_resume_hidden_through_run")]

    operations = [
        migrations.CreateModel(
            name="WatchRoom",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("info_hash", models.CharField(blank=True, max_length=40)),
                ("file_index", models.PositiveIntegerField(default=0)),
                ("file_name", models.TextField(blank=True)),
                ("content_type", models.CharField(blank=True, max_length=32)),
                ("external_audio", models.JSONField(blank=True, default=list)),
                ("media_revision", models.PositiveBigIntegerField(default=0)),
                ("revision", models.PositiveBigIntegerField(default=0)),
                ("position", models.FloatField(default=0)),
                ("paused", models.BooleanField(default=True)),
                ("updated_at", models.DateTimeField(default=django.utils.timezone.now)),
            ],
        ),
    ]

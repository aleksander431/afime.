from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("anime_tracker", "0013_watchroom"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="MagnetPlayback",
            fields=[
                ("user", models.OneToOneField(
                    primary_key=True, serialize=False, on_delete=django.db.models.deletion.CASCADE,
                    to=settings.AUTH_USER_MODEL,
                )),
                ("info_hash", models.CharField(max_length=40)),
                ("file_index", models.PositiveIntegerField()),
                ("file_name", models.TextField()),
                ("position_seconds", models.PositiveIntegerField(default=0)),
                ("playback_run", models.PositiveBigIntegerField(default=0)),
                ("playback_sequence", models.PositiveBigIntegerField(default=0)),
            ],
        ),
    ]

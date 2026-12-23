from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("anime_tracker", "0025_lite_playback")]
    operations = [
        migrations.AddField(
            model_name="integrationcheck", name="tracker_counts",
            field=models.JSONField(default=dict, blank=True),
        ),
    ]

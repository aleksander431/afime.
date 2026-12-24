from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("anime_tracker", "0026_tracker_counts")]
    operations = [
        migrations.AddField(
            model_name="integrationcheck", name="history",
            field=models.JSONField(default=list, blank=True),
        ),
    ]

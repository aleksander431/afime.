from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("anime_tracker", "0014_magnetplayback")]

    operations = [
        migrations.AddField(
            model_name="watchroom", name="auto_next", field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="watchroom", name="cancelled_next_media", field=models.PositiveBigIntegerField(default=0),
        ),
    ]

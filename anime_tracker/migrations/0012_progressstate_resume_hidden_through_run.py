from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("anime_tracker", "0011_preferred_dub"),
    ]

    operations = [
        migrations.AddField(
            model_name="progressstate",
            name="resume_hidden_through_run",
            field=models.PositiveBigIntegerField(default=0),
        ),
    ]

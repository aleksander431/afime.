import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("anime_tracker", "0015_watchroom_auto_next"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="WatchRoomPresence",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("user", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to=settings.AUTH_USER_MODEL)),
                ("visit", models.UUIDField()),
                ("last_seen", models.DateTimeField(db_index=True)),
                ("has_left", models.BooleanField(default=False)),
            ],
            options={"constraints": [models.UniqueConstraint(fields=("user", "visit"), name="unique_watch_room_visit")]},
        ),
    ]

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("anime_tracker", "0016_watchroom_presence"),
    ]

    operations = [
        migrations.AddField(
            model_name="watchroompresence",
            name="status",
            field=models.CharField(
                choices=[("watching", "Смотрит"), ("paused", "На паузе"), ("loading", "Загрузка"),
                         ("reconnecting", "Переподключается"), ("error", "Ошибка видео"), ("present", "В комнате")],
                default="present", max_length=16,
            ),
        ),
    ]

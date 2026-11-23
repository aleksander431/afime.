from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("anime_tracker", "0008_notificationpreference_syncstate_and_more"),
    ]

    operations = [
        migrations.AlterModelTable(name="episodenotification", table="anime_tracker_episodenotification"),
        migrations.RenameModel(old_name="EpisodeNotification", new_name="Notification"),
    ]

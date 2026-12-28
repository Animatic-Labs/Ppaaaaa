from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("cartoons", "0052_leafentry_actor_user")]

    operations = [
        migrations.AddField(
            model_name="userpreference",
            name="fan_manual_until",
            field=models.DateField(null=True, blank=True),
        ),
    ]

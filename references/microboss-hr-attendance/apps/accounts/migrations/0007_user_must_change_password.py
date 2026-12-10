from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('accounts', '0006_add_model_ordering')]

    operations = [
        migrations.AddField(
            model_name='user',
            name='must_change_password',
            field=models.BooleanField(default=False, verbose_name='Must change password at next login'),
        ),
    ]

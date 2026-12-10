from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('notifications', '0007_restore_script_notification_types')]

    operations = [
        migrations.AlterField(
            model_name='notification',
            name='notification_type',
            field=models.CharField(choices=[('Assignment', 'Assignment'), ('Script_Submit', 'Script Submit'), ('Script_Approve', 'Script Approval'), ('Script_Reject', 'Script Rejected'), ('Notice', 'Notice'), ('Registration', 'Registration'), ('Welcome', 'Swagtam'), ('Leave', 'Leave Workflow')], db_index=True, max_length=30, verbose_name='Type'),
        ),
    ]

from django.db import migrations, models


class Migration(migrations.Migration):
    """Restore the assignment and script notification types.

    Migration 0006 trimmed these when the News Intake feature was removed in
    9cc0821. apps/scripts/signals.py emits Script_Submit and Script_Approve, so
    without them the restored approval workflow writes values the field's
    choices do not allow.
    """

    dependencies = [
        ('notifications', '0006_alter_notification_notification_type'),
    ]

    operations = [
        migrations.AlterField(
            model_name='notification',
            name='notification_type',
            field=models.CharField(
                choices=[
                    ('Assignment', 'Assignment'),
                    ('Script_Submit', 'Script Submit'),
                    ('Script_Approve', 'Script Approval'),
                    ('Script_Reject', 'Script Rejected'),
                    ('Notice', 'Notice'),
                    ('Registration', 'Registration'),
                    ('Welcome', 'Swagtam'),
                ],
                db_index=True, max_length=30, verbose_name='Type',
            ),
        ),
    ]

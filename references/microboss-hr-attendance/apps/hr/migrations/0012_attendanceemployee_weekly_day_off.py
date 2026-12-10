from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('hr', '0011_leave_attendance_compensatory_holidays')]

    operations = [
        migrations.AddField(
            model_name='attendanceemployee',
            name='weekly_day_off',
            field=models.PositiveSmallIntegerField(blank=True, null=True, choices=[
                (0, 'Monday'), (1, 'Tuesday'), (2, 'Wednesday'), (3, 'Thursday'),
                (4, 'Friday'), (5, 'Saturday'), (6, 'Sunday'),
            ]),
        ),
    ]

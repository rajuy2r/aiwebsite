from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('hr', '0008_attendance_employee_directory')]

    operations = [
        migrations.AddConstraint(
            model_name='attendance',
            constraint=models.UniqueConstraint(
                fields=('employee', 'date'),
                name='hr_attendance_employee_date_uniq',
            ),
        ),
    ]

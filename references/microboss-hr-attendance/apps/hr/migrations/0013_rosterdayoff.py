from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('hr', '0012_attendanceemployee_weekly_day_off')]

    operations = [
        migrations.CreateModel(
            name='RosterDayOff',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('week_start', models.DateField(db_index=True, editable=False)),
                ('off_date', models.DateField()),
                ('employee', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE,
                                               related_name='roster_days_off', to='hr.attendanceemployee')),
            ],
            options={
                'ordering': ['off_date', 'employee__employee_code'],
                'constraints': [models.UniqueConstraint(fields=('employee', 'week_start'),
                                                        name='hr_one_day_off_per_roster_week')],
            },
        ),
    ]

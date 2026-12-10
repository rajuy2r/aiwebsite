import datetime
import django.core.validators
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
from django.db.models import F


def seed_default_shifts(apps, schema_editor):
    Shift = apps.get_model('hr', 'Shift')
    db = schema_editor.connection.alias
    Shift.objects.using(db).get_or_create(code='F24', defaults={
        'name': 'Flexible 24-hour', 'start_time': datetime.time(0, 0),
        'end_time': datetime.time(0, 0), 'duty_hours': 8,
        'break_duration_minutes': 0, 'late_grace_minutes': 0,
        'is_flexible_24h': True, 'is_active': True,
    })
    Shift.objects.using(db).get_or_create(code='NGT', defaults={
        'name': 'Night Shift 23:00–07:00', 'start_time': datetime.time(23, 0),
        'end_time': datetime.time(7, 0), 'duty_hours': 8,
        'break_duration_minutes': 0, 'late_grace_minutes': 0,
        'is_flexible_24h': False, 'is_active': True,
    })
    Attendance = apps.get_model('hr', 'Attendance')
    Attendance.objects.using(db).filter(
        clock_in__isnull=False, clock_out__isnull=False, clock_out__lt=F('clock_in')
    ).update(clock_out_next_day=True)


class Migration(migrations.Migration):
    dependencies = [
        ('hr', '0009_fix_attendance_employee_date_unique'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField('shift', 'is_flexible_24h', models.BooleanField(default=False, verbose_name='Flexible 24-hour shift')),
        migrations.AlterField('shift', 'duty_hours', models.DecimalField(decimal_places=1, default=8, max_digits=4, validators=[django.core.validators.MinValueValidator(0.5), django.core.validators.MaxValueValidator(10)], verbose_name='Duty Hours')),
        migrations.AddField('attendance', 'clock_out_next_day', models.BooleanField(default=False)),
        migrations.RunPython(seed_default_shifts, migrations.RunPython.noop),
        migrations.CreateModel(
            name='SalaryProfile',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('basic_salary', models.DecimalField(decimal_places=2, default=0, max_digits=12, validators=[django.core.validators.MinValueValidator(0)])),
                ('dearness_allowance', models.DecimalField(decimal_places=2, default=0, max_digits=12, validators=[django.core.validators.MinValueValidator(0)])),
                ('ad_hoc_interim', models.DecimalField(decimal_places=2, default=0, max_digits=12, validators=[django.core.validators.MinValueValidator(0)])),
                ('other_monthly_allowances', models.DecimalField(decimal_places=2, default=0, max_digits=12, validators=[django.core.validators.MinValueValidator(0)])),
                ('wage_category', models.CharField(blank=True, help_text='Sector and grade/category used for the applicable minimum wage gazette.', max_length=160)),
                ('minimum_wage_reference', models.DecimalField(decimal_places=2, default=0, max_digits=12, validators=[django.core.validators.MinValueValidator(0)])),
                ('is_active', models.BooleanField(db_index=True, default=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('employee', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='salary_profile', to='hr.attendanceemployee')),
                ('updated_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='updated_salary_profiles', to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.CreateModel(
            name='PayrollStatement',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('year', models.PositiveSmallIntegerField()),
                ('month', models.PositiveSmallIntegerField()),
                ('basic_salary', models.DecimalField(decimal_places=2, default=0, max_digits=12)),
                ('dearness_allowance', models.DecimalField(decimal_places=2, default=0, max_digits=12)),
                ('ad_hoc_interim', models.DecimalField(decimal_places=2, default=0, max_digits=12)),
                ('other_monthly_allowances', models.DecimalField(decimal_places=2, default=0, max_digits=12)),
                ('overtime_minutes', models.PositiveIntegerField(default=0)),
                ('overtime_pay', models.DecimalField(decimal_places=2, default=0, max_digits=12)),
                ('bonus', models.DecimalField(decimal_places=2, default=0, max_digits=12)),
                ('other_additions', models.DecimalField(decimal_places=2, default=0, max_digits=12)),
                ('deductions', models.DecimalField(decimal_places=2, default=0, max_digits=12)),
                ('net_amount', models.DecimalField(decimal_places=2, default=0, max_digits=12)),
                ('wage_category', models.CharField(blank=True, max_length=160)),
                ('minimum_wage_reference', models.DecimalField(decimal_places=2, default=0, max_digits=12)),
                ('note', models.CharField(blank=True, max_length=500)),
                ('is_final', models.BooleanField(default=False)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('employee', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='payroll_statements', to='hr.attendanceemployee')),
                ('prepared_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='prepared_payroll_statements', to=settings.AUTH_USER_MODEL)),
            ],
            options={'ordering': ['-year', '-month', 'employee__name']},
        ),
        migrations.AddConstraint('payrollstatement', models.UniqueConstraint(fields=('employee', 'year', 'month'), name='hr_payroll_employee_period_uniq')),
        migrations.AddIndex('payrollstatement', models.Index(fields=['year', 'month'], name='hr_payroll_period_idx')),
    ]

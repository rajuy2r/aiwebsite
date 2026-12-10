import django.core.validators
import django.db.models.deletion
import uuid
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('hr', '0006_seed_common_bd_leave_types'),
    ]

    operations = [
        migrations.CreateModel(
            name='Attendance',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('date', models.DateField(db_index=True)),
                ('department', models.CharField(blank=True, db_index=True, max_length=120)),
                ('timetable', models.CharField(blank=True, max_length=120)),
                ('scheduled_check_in', models.TimeField(blank=True, null=True)),
                ('scheduled_check_out', models.TimeField(blank=True, null=True)),
                ('duty_duration_minutes', models.PositiveSmallIntegerField(default=0)),
                ('late_grace_minutes', models.PositiveSmallIntegerField(default=0)),
                ('break_duration_minutes', models.PositiveSmallIntegerField(blank=True, null=True)),
                ('work_day', models.DecimalField(decimal_places=1, default=1, max_digits=2, validators=[django.core.validators.MinValueValidator(0), django.core.validators.MaxValueValidator(1)])),
                ('clock_in', models.TimeField(blank=True, null=True)),
                ('clock_out', models.TimeField(blank=True, null=True)),
                ('total_minutes', models.PositiveSmallIntegerField(default=0)),
                ('source', models.CharField(choices=[('manual', 'Manual entry'), ('zkteco', 'ZKTeco transcription'), ('import', 'CSV import')], default='manual', max_length=12)),
                ('note', models.CharField(blank=True, max_length=300)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('created_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='created_attendance_records', to=settings.AUTH_USER_MODEL)),
                ('employee', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='attendance_records', to=settings.AUTH_USER_MODEL)),
            ],
            options={'verbose_name': 'Attendance Record', 'verbose_name_plural': 'Attendance Records', 'ordering': ['-date', 'employee__full_name']},
        ),
        migrations.AddField(model_name='shift', name='duty_hours', field=models.DecimalField(decimal_places=1, default=8, max_digits=4, verbose_name='Duty Hours')),
        migrations.AddField(model_name='shift', name='break_duration_minutes', field=models.PositiveSmallIntegerField(default=0, verbose_name='Break Duration (minutes)')),
        migrations.AddField(model_name='shift', name='late_grace_minutes', field=models.PositiveSmallIntegerField(default=0, verbose_name='Late Grace (minutes)')),
        migrations.AddField(model_name='attendance', name='shift', field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='attendance_records', to='hr.shift')),
        migrations.AddConstraint(model_name='attendance', constraint=models.UniqueConstraint(fields=('employee', 'date'), name='hr_attendance_employee_date_uniq')),
        migrations.AddIndex(model_name='attendance', index=models.Index(fields=['date', 'department'], name='hr_attend_date_dep_4ca0c4_idx')),
        migrations.AddIndex(model_name='attendance', index=models.Index(fields=['employee', 'date'], name='hr_attend_employee_3ee32c_idx')),
        migrations.CreateModel(
            name='ShiftChangeRequest',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('date', models.DateField(db_index=True)),
                ('reason', models.TextField()),
                ('status', models.CharField(choices=[('pending', 'Pending'), ('approved', 'Approved'), ('rejected', 'Rejected'), ('cancelled', 'Cancelled')], db_index=True, default='pending', max_length=12)),
                ('reviewed_at', models.DateTimeField(blank=True, null=True)),
                ('review_note', models.CharField(blank=True, max_length=500)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('current_shift', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='change_requests_from', to='hr.shift')),
                ('employee', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='shift_change_requests', to=settings.AUTH_USER_MODEL)),
                ('requested_shift', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='change_requests_to', to='hr.shift')),
                ('reviewed_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='reviewed_shift_change_requests', to=settings.AUTH_USER_MODEL)),
            ],
            options={'ordering': ['-created_at']},
        ),
        migrations.AddIndex(model_name='shiftchangerequest', index=models.Index(fields=['date', 'status'], name='hr_shiftchange_date_status_idx')),
    ]

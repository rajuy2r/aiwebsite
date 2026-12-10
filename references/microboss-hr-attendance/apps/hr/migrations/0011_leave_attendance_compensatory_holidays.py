import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('hr', '0010_flexible_overnight_payroll'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='CompensatoryHoliday',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('worked_on_date', models.DateField(db_index=True)),
                ('requested_date', models.DateField(db_index=True)),
                ('reason', models.TextField(blank=True)),
                ('status', models.CharField(choices=[('pending', 'Pending review'), ('approved', 'Approved / available'), ('rejected', 'Rejected'), ('used', 'Taken')], db_index=True, default='pending', max_length=12)),
                ('reviewed_at', models.DateTimeField(blank=True, null=True)),
                ('review_note', models.CharField(blank=True, max_length=500)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('employee', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='compensatory_holidays', to=settings.AUTH_USER_MODEL)),
                ('reviewed_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='reviewed_compensatory_holidays', to=settings.AUTH_USER_MODEL)),
            ],
            options={'ordering': ['-created_at']},
        ),
        migrations.AddField(
            model_name='attendance', name='leave_request',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='attendance_records', to='hr.leaverequest'),
        ),
        migrations.AddField(
            model_name='attendance', name='compensatory_holiday',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='attendance_records', to='hr.compensatoryholiday'),
        ),
        migrations.AlterField(
            model_name='attendance', name='source',
            field=models.CharField(choices=[('manual', 'Manual entry'), ('zkteco', 'ZKTeco transcription'), ('import', 'CSV import'), ('leave', 'Approved leave'), ('comp_off', 'Compensatory holiday')], default='manual', max_length=12),
        ),
        migrations.AddConstraint(
            model_name='compensatoryholiday',
            constraint=models.UniqueConstraint(fields=('employee', 'worked_on_date'), name='hr_compoff_employee_workdate_uniq'),
        ),
        migrations.AddIndex(
            model_name='compensatoryholiday',
            index=models.Index(fields=['employee', 'status'], name='hr_compoff_employee_status_idx'),
        ),
    ]

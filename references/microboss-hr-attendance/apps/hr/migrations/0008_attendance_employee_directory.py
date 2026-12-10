import uuid

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def move_attendance_to_directory(apps, schema_editor):
    User = apps.get_model(*settings.AUTH_USER_MODEL.split('.'))
    Person = apps.get_model('hr', 'AttendanceEmployee')
    Attendance = apps.get_model('hr', 'Attendance')
    db = schema_editor.connection.alias
    mapped = {}
    for user in User.objects.using(db).all().iterator():
        code = (getattr(user, 'office_id', '') or '').strip() or f'CMS-{user.pk}'
        person, _ = Person.objects.using(db).get_or_create(
            employee_code=code,
            defaults={'name': getattr(user, 'full_name', '') or user.get_username(),
                      'department': '', 'user_id': user.pk, 'source': 'cms'},
        )
        mapped[str(user.pk)] = person.pk
    for row in Attendance.objects.using(db).all().iterator():
        row.employee_new_id = mapped.get(str(row.employee_id))
        row.save(update_fields=['employee_new'], using=db)


class Migration(migrations.Migration):
    dependencies = [
        ('hr', '0007_attendance_manual_records'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='AttendanceEmployee',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('employee_code', models.CharField(max_length=32, unique=True)),
                ('name', models.CharField(max_length=160)),
                ('department', models.CharField(blank=True, db_index=True, max_length=120)),
                ('source', models.CharField(default='zkteco', max_length=20)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('user', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='attendance_identity', to=settings.AUTH_USER_MODEL)),
            ],
            options={'verbose_name': 'Attendance Employee', 'verbose_name_plural': 'Attendance Employees', 'ordering': ['name', 'employee_code']},
        ),
        migrations.AddField(
            model_name='attendance', name='source_data',
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name='attendance', name='employee_new',
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.CASCADE, related_name='+', to='hr.attendanceemployee'),
        ),
        migrations.RunPython(move_attendance_to_directory, migrations.RunPython.noop),
        # Remove the old employee/date constraint before SQLite rebuilds the
        # table for RemoveField. Otherwise its temporary NewAttendance table
        # retains a constraint referencing the field being removed.
        migrations.RemoveConstraint(
            model_name='attendance',
            name='hr_attendance_employee_date_uniq',
        ),
        migrations.RemoveField(model_name='attendance', name='employee'),
        migrations.RenameField(model_name='attendance', old_name='employee_new', new_name='employee'),
        migrations.AlterField(
            model_name='attendance', name='employee',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='attendance_records', to='hr.attendanceemployee'),
        ),
        migrations.AlterModelOptions(
            name='attendance', options={'ordering': ['-date', 'employee__name'], 'verbose_name': 'Attendance Record', 'verbose_name_plural': 'Attendance Records'},
        ),
    ]

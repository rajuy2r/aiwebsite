import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def set_common_bd_leave_defaults(apps, schema_editor):
    LeaveType = apps.get_model('hr', 'LeaveType')
    for item in LeaveType.objects.all():
        label = f'{item.code} {item.name}'.lower().replace('_', ' ')
        if 'casual' in label:
            item.days_per_year = 10
            item.carry_forward = False
            item.accrual_work_days = 0
            item.save(update_fields=['days_per_year', 'carry_forward', 'accrual_work_days'])
        elif 'sick' in label or 'sickness' in label:
            item.days_per_year = 14
            item.carry_forward = False
            item.accrual_work_days = 0
            item.requires_medical_certificate = True
            item.save(update_fields=['days_per_year', 'carry_forward', 'accrual_work_days', 'requires_medical_certificate'])
        elif any(word in label for word in ('annual', 'earned', 'earn leave')):
            item.days_per_year = 0
            item.carry_forward = True
            item.accrual_work_days = 18
            item.carry_forward_cap = 60
            item.save(update_fields=['days_per_year', 'carry_forward', 'accrual_work_days', 'carry_forward_cap'])


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('hr', '0004_delete_attendance'),
    ]

    operations = [
        migrations.AddField(model_name='leavetype', name='accrual_work_days', field=models.PositiveSmallIntegerField(default=0, help_text='0 for fixed yearly entitlement; e.g. 18 means 1 day per 18 days worked.', verbose_name='Work Days Per Earned Day')),
        migrations.AddField(model_name='leavetype', name='carry_forward_cap', field=models.PositiveSmallIntegerField(default=60, verbose_name='Carry Forward Cap')),
        migrations.AddField(model_name='leavetype', name='requires_medical_certificate', field=models.BooleanField(default=False, verbose_name='Medical Certificate Required')),
        migrations.AddField(model_name='leaverequest', name='comments', field=models.TextField(blank=True, verbose_name='Additional Comments')),
        migrations.AddField(model_name='leaverequest', name='contact_no', field=models.CharField(blank=True, max_length=40, verbose_name='Contact Number')),
        migrations.AddField(model_name='leaverequest', name='duration_type', field=models.CharField(choices=[('full', 'Full day'), ('half', 'Half day'), ('hourly', 'Hourly')], default='full', max_length=12, verbose_name='Duration Type')),
        migrations.AddField(model_name='leaverequest', name='hours', field=models.DecimalField(blank=True, decimal_places=1, max_digits=4, null=True, verbose_name='Hours')),
        migrations.AddField(model_name='leaverequest', name='leave_address', field=models.CharField(blank=True, max_length=300, verbose_name='Address During Leave')),
        migrations.AddField(model_name='leaverequest', name='medical_certificate', field=models.FileField(blank=True, null=True, upload_to='leave_certificates/%Y/%m/', verbose_name='Medical Certificate')),
        migrations.AddField(model_name='leaverequest', name='payment_status', field=models.CharField(choices=[('with_pay', 'With pay'), ('without_pay', 'Without pay')], default='with_pay', max_length=12, verbose_name='Payment')),
        migrations.AddField(model_name='leaverequest', name='recommended_at', field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name='leaverequest', name='recommended_by', field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='recommended_leave_requests', to=settings.AUTH_USER_MODEL, verbose_name='Recommended By')),
        migrations.AddField(model_name='leaverequest', name='recommender', field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='leave_recommendations', to=settings.AUTH_USER_MODEL, verbose_name='Recommend By')),
        migrations.AddField(model_name='leavebalance', name='carried_days', field=models.DecimalField(decimal_places=1, default=0, max_digits=5, verbose_name='Carry Over Days')),
        migrations.AddField(model_name='leavebalance', name='days_worked', field=models.PositiveIntegerField(default=0, verbose_name='Days Worked')),
        migrations.AddField(model_name='leavebalance', name='encashed_days', field=models.DecimalField(decimal_places=1, default=0, max_digits=5, verbose_name='Encashed Days')),
        migrations.AlterField(model_name='leaverequest', name='total_days', field=models.DecimalField(decimal_places=2, editable=False, max_digits=6, verbose_name='Total Days')),
        migrations.AlterField(model_name='leavebalance', name='total_days', field=models.DecimalField(decimal_places=2, max_digits=6, verbose_name='Total Days')),
        migrations.AlterField(model_name='leavebalance', name='used_days', field=models.DecimalField(decimal_places=2, default=0, max_digits=6, verbose_name='Used Days')),
        migrations.AlterField(model_name='leavebalance', name='carried_days', field=models.DecimalField(decimal_places=2, default=0, max_digits=6, verbose_name='Carry Over Days')),
        migrations.AlterField(model_name='leavebalance', name='encashed_days', field=models.DecimalField(decimal_places=2, default=0, max_digits=6, verbose_name='Encashed Days')),
        migrations.AlterField(model_name='leaverequest', name='status', field=models.CharField(choices=[('pending', 'Pending'), ('recommended', 'Recommended'), ('approved', 'Approved'), ('rejected', 'Rejected'), ('cancelled', 'Cancelled')], db_index=True, default='pending', max_length=20, verbose_name='Status')),
        migrations.RunPython(set_common_bd_leave_defaults, migrations.RunPython.noop),
    ]

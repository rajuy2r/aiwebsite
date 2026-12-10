from django.db import migrations


def seed_leave_types(apps, schema_editor):
    LeaveType = apps.get_model('hr', 'LeaveType')
    policies = [
        ('CASUAL', 'Casual Leave', {'days_per_year': 10, 'carry_forward': False, 'accrual_work_days': 0, 'carry_forward_cap': 0, 'requires_medical_certificate': False, 'sort_order': 1}),
        ('SICK', 'Sick Leave', {'days_per_year': 14, 'carry_forward': False, 'accrual_work_days': 0, 'carry_forward_cap': 0, 'requires_medical_certificate': True, 'sort_order': 2}),
        ('EARNED', 'Earned Leave', {'days_per_year': 0, 'carry_forward': True, 'accrual_work_days': 18, 'carry_forward_cap': 60, 'requires_medical_certificate': False, 'sort_order': 3}),
    ]
    for code, name, defaults in policies:
        existing = LeaveType.objects.filter(code__iexact=code).first()
        if not existing:
            word = code.lower()[:4]
            existing = LeaveType.objects.filter(name__icontains=word).first()
        if not existing:
            LeaveType.objects.create(code=code, name=name, **defaults)


class Migration(migrations.Migration):
    dependencies = [('hr', '0005_leave_workflow_and_balances')]
    operations = [migrations.RunPython(seed_leave_types, migrations.RunPython.noop)]

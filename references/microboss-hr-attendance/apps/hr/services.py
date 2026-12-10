from decimal import Decimal
from datetime import timedelta

from django.db.models import Sum
from django.utils import timezone

from .models import Attendance, AttendanceEmployee, CompensatoryHoliday, DutyRoster, LeaveBalance, LeaveRequest


def sync_approved_leave_attendance(leave):
    """Reflect an approved request in the employee's attendance calendar."""
    identity = AttendanceEmployee.objects.filter(user=leave.employee).first()
    if not identity:
        return 0
    created = 0
    day = leave.start_date
    while day <= leave.end_date:
        record = Attendance.objects.filter(employee=identity, date=day).first()
        if record and record.leave_request_id not in (None, leave.pk):
            day += timedelta(days=1)
            continue
        if record:
            if not record.leave_request_id:
                record.leave_request = leave
                record.save(update_fields=['leave_request', 'updated_at'])
        else:
            roster = DutyRoster.objects.filter(employee=leave.employee, date=day).select_related('shift').first()
            Attendance.objects.create(
                employee=identity,
                date=day,
                department=identity.department,
                shift=roster.shift if roster else None,
                work_day=Decimal('0') if leave.duration_type == 'full' else Decimal('1'),
                source=Attendance.Source.LEAVE,
                note=f'Approved {leave.leave_type.name} leave',
                leave_request=leave,
            )
            created += 1
        day += timedelta(days=1)
    return created


def clear_leave_attendance(leave):
    Attendance.objects.filter(leave_request=leave, source=Attendance.Source.LEAVE).delete()
    Attendance.objects.filter(leave_request=leave).update(leave_request=None)


def recalculate_leave_balance(leave):
    balance, _ = LeaveBalance.objects.get_or_create(
        employee=leave.employee,
        leave_type=leave.leave_type,
        year=leave.start_date.year,
        defaults={'total_days': leave.leave_type.days_per_year},
    )
    balance.used_days = LeaveRequest.objects.filter(
        employee=leave.employee,
        leave_type=leave.leave_type,
        status=LeaveRequest.Status.APPROVED,
        start_date__year=leave.start_date.year,
    ).aggregate(total=Sum('total_days'))['total'] or Decimal('0')
    balance.save(update_fields=['used_days'])


def sync_compensatory_holiday_attendance(request):
    identity = AttendanceEmployee.objects.filter(user=request.employee).first()
    if not identity:
        return
    record = Attendance.objects.filter(employee=identity, date=request.requested_date).first()
    if record and (record.clock_in or record.clock_out or record.total_minutes):
        raise ValueError('Attendance already shows work on the selected alternative holiday date.')
    if record:
        record.compensatory_holiday = request
        record.source = Attendance.Source.COMP_OFF
        record.work_day = Decimal('0')
        record.note = 'Approved alternative holiday'
        record.save(update_fields=['compensatory_holiday', 'source', 'work_day', 'note', 'updated_at'])
    else:
        Attendance.objects.create(
            employee=identity,
            date=request.requested_date,
            department=identity.department,
            source=Attendance.Source.COMP_OFF,
            work_day=Decimal('0'),
            note='Approved alternative holiday',
            compensatory_holiday=request,
        )


def refresh_compensatory_usage(employee):
    CompensatoryHoliday.objects.filter(
        employee=employee,
        status=CompensatoryHoliday.Status.APPROVED,
        requested_date__lt=timezone.localdate(),
    ).update(status=CompensatoryHoliday.Status.USED)

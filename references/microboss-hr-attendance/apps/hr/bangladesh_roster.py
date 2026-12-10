from collections import defaultdict
from datetime import datetime, time, timedelta
from fractions import Fraction

from django.utils import timezone

from .models import DutyRoster


# Starter coverage for a small newsroom. Apply each profile only to the
# appropriate shifts. These are operational defaults.
COVERAGE_PROFILES = {
    'pcr-bulletin': ('PCR · Live bulletin', ('Vision Mixer', 'Graphics Operator', 'Audio Engineer')),
    'mcr': ('MCR · Transmission', ('Master Control Operator',)),
    'ingest': ('Ingest', ('Ingest Operator',)),
    'playout': ('Playout', ('Playout Operator',)),
}


def shift_window(row, zone):
    starts = timezone.make_aware(datetime.combine(row.date, row.shift.start_time), zone)
    ends = timezone.make_aware(datetime.combine(row.date, row.shift.end_time), zone)
    if ends <= starts:
        ends += timedelta(days=1)
    return starts, ends


def work_week_start(moment):
    friday = moment.date() - timedelta(days=(moment.weekday() - 4) % 7)
    start = timezone.make_aware(datetime.combine(friday, time(6)), moment.tzinfo)
    return start if start <= moment else start - timedelta(days=7)


def planned_work_minutes(starts, ends, break_minutes):
    elapsed = int((ends - starts).total_seconds() // 60)
    net = max(0, elapsed - break_minutes)
    by_week = {}
    cursor = starts
    while cursor < ends:
        week = work_week_start(cursor)
        stop = min(ends, week + timedelta(days=7))
        minutes = int((stop - cursor).total_seconds() // 60)
        by_week[week] = Fraction(net * minutes, elapsed) if elapsed else Fraction(0)
        cursor = stop
    return net, by_week


def bangladesh_workload(start, end):
    """Estimate planned work against sections 100 and 102 of the Labour Act."""
    zone = timezone.get_default_timezone()
    first = work_week_start(timezone.make_aware(datetime.combine(start, time.min), zone))
    last = work_week_start(timezone.make_aware(datetime.combine(end, time.max), zone))
    boundary = last + timedelta(days=7)
    rows = DutyRoster.objects.filter(
        date__range=(first.date() - timedelta(days=1), boundary.date()),
        employee__is_active=True,
    ).select_related('shift', 'employee')
    daily = defaultdict(Fraction)
    weekly = defaultdict(Fraction)
    incomplete_weeks = set()
    names = {}
    for row in rows:
        names[row.employee_id] = row.employee.full_name or row.employee.username
        if row.shift.is_flexible_24h:
            earliest = timezone.make_aware(datetime.combine(row.date, time.min), zone)
            latest = earliest + timedelta(days=1, hours=float(row.shift.duty_hours), minutes=row.shift.break_duration_minutes)
            for week in {work_week_start(earliest), work_week_start(latest - timedelta(microseconds=1))}:
                if first <= week <= last:
                    incomplete_weeks.add((row.employee_id, week))
            continue
        clock_in, clock_out = shift_window(row, zone)
        net, parts = planned_work_minutes(clock_in, clock_out, row.shift.break_duration_minutes)
        if start <= row.date <= end:
            # Overnight hours are credited to the day the shift started for daily review.
            daily[row.employee_id, row.date] += net
        for week, minutes in parts.items():
            if first <= week <= last:
                weekly[row.employee_id, week] += minutes

    def alerts(totals, ordinary, maximum, incomplete=()):
        return [
            {'employee': names[employee], 'date': period, 'hours': round(float(minutes / 60), 2),
             'over_maximum': minutes > maximum * 60, 'incomplete': (employee, period) in incomplete}
            for (employee, period), minutes in sorted(totals.items(), key=lambda item: (item[0][1], names[item[0][0]]))
            if minutes > ordinary * 60
        ]

    return {
        'daily_hours_alerts': alerts(daily, 8, 10),
        'weekly_hours_alerts': alerts(weekly, 48, 60, incomplete_weeks),
        'incomplete_workload': len(incomplete_weeks),
    }

from collections import Counter, defaultdict
from datetime import datetime, time, timedelta
from types import SimpleNamespace

from django.db.models import Q
from django.utils import timezone

from .bangladesh_roster import planned_work_minutes, shift_window, work_week_start
from .broadcast_models import BroadcastCertification, BroadcastShiftRequirement
from .broadcast_readiness import match_coverage
from .models import AttendanceEmployee, CompensatoryHoliday, DutyRoster, LeaveRequest, RosterDayOff


def draft_broadcast_roster(start, end, minimum_rest_hours):
    """Propose additional shifts without changing the saved roster."""
    zone = timezone.get_default_timezone()
    now = timezone.now()
    min_rest = timedelta(hours=minimum_rest_hours)
    rules_by_shift = defaultdict(list)
    for rule in BroadcastShiftRequirement.objects.filter(
        shift__is_active=True, shift__is_flexible_24h=False,
    ).select_related('skill', 'shift').order_by('shift__start_time', 'shift_id', 'skill__name'):
        rules_by_shift[rule.shift_id].append(rule)
    if not rules_by_shift:
        return {'assignments': [], 'gaps': [], 'has_rules': False}

    credentials = defaultdict(list)
    employees = {}
    for cert in BroadcastCertification.objects.filter(
        employee__is_active=True, valid_from__lte=end, skill_id__in={
            rule.skill_id for rules in rules_by_shift.values() for rule in rules
        },
    ).filter(Q(valid_until__isnull=True) | Q(valid_until__gte=start)).select_related('employee').order_by('employee_id'):
        credentials[cert.employee_id].append(cert)
        employees[cert.employee_id] = cert.employee

    scan_from = work_week_start(timezone.make_aware(datetime.combine(start, time.min), zone)).date()
    scan_until = work_week_start(timezone.make_aware(datetime.combine(end + timedelta(days=1), time.max), zone)).date()
    assignments = defaultdict(list)
    weekly = defaultdict(Counter)
    flexible_weeks = defaultdict(set)
    daily = defaultdict(Counter)
    saved_crews = defaultdict(set)
    for row in DutyRoster.objects.filter(
        employee_id__in=employees, date__range=(scan_from - timedelta(days=2), scan_until + timedelta(days=8)),
    ).select_related('shift'):
        employee_id = row.employee_id
        saved_crews[row.date, row.shift_id].add(employee_id)
        if row.shift.is_flexible_24h:
            opens = timezone.make_aware(datetime.combine(row.date, time.min), zone)
            closes = opens + timedelta(days=1, hours=float(row.shift.duty_hours), minutes=row.shift.break_duration_minutes)
            flexible_weeks[employee_id].update((work_week_start(opens), work_week_start(closes - timedelta(microseconds=1))))
            assignments[employee_id].append((opens, closes))
        else:
            opens, closes = shift_window(row, zone)
            net, parts = planned_work_minutes(opens, closes, row.shift.break_duration_minutes)
            weekly[employee_id].update(parts)
            daily[employee_id][row.date] += net
            assignments[employee_id].append((opens, closes))

    leave_days = set()
    for leave in LeaveRequest.objects.filter(
        employee_id__in=employees, status=LeaveRequest.Status.APPROVED,
        start_date__lte=end + timedelta(days=1), end_date__gte=start,
    ).only('employee_id', 'start_date', 'end_date'):
        day = max(start, leave.start_date)
        while day <= min(end + timedelta(days=1), leave.end_date):
            leave_days.add((leave.employee_id, day))
            day += timedelta(days=1)
    leave_days.update(CompensatoryHoliday.objects.filter(
        employee_id__in=employees, requested_date__range=(start, end + timedelta(days=1)),
        status__in=(CompensatoryHoliday.Status.APPROVED, CompensatoryHoliday.Status.USED),
    ).values_list('employee_id', 'requested_date'))
    recurring = defaultdict(set)
    for user, weekday in AttendanceEmployee.objects.filter(
        user_id__in=employees, weekly_day_off__isnull=False,
    ).values_list('user_id', 'weekly_day_off'):
        recurring[user].add(weekday)
    roster_days_off = defaultdict(set)
    for user, week, off_date in RosterDayOff.objects.filter(
        employee__user_id__in=employees, week_start__range=(start - timedelta(days=6), end + timedelta(days=1)),
    ).values_list('employee__user_id', 'week_start', 'off_date'):
        roster_days_off[user, week].add(off_date)

    def available(employee_id, day):
        if (employee_id, day) in leave_days:
            return False
        specific = roster_days_off.get((employee_id, day - timedelta(days=day.weekday())))
        return day not in specific if specific else day.weekday() not in recurring[employee_id]

    suggestions, gaps = [], []
    for offset in range((end - start).days + 1):
        day = start + timedelta(days=offset)
        for shift_id, rules in rules_by_shift.items():
            shift = rules[0].shift
            begins, ends = shift_window(SimpleNamespace(date=day, shift=shift), zone)
            if begins <= now:
                continue
            last_day = (ends - timedelta(microseconds=1)).date()
            net, parts = planned_work_minutes(begins, ends, shift.break_duration_minutes)
            minimum_break = 60 if net > 360 else 30 if net > 300 else 0
            block_reason = ''
            if not 0 < net <= 480:
                block_reason = 'Review the planned shift duration.'
            elif shift.break_duration_minutes < minimum_break:
                block_reason = 'Review the meal and rest break.'
            saved = saved_crews[day, shift_id]
            eligible = defaultdict(list)
            ranked = sorted(employees, key=lambda pk: (
                pk not in saved, sum(weekly[pk][week] for week in parts), str(pk)
            ))
            for employee_id in ranked:
                if not all(available(employee_id, d) for d in {day, last_day}):
                    continue
                if employee_id not in saved:
                    if block_reason or net + daily[employee_id][day] > 8 * 60:
                        continue
                    if any(week in flexible_weeks[employee_id] or weekly[employee_id][week] + part > 48 * 60
                           for week, part in parts.items()):
                        continue
                    if any(begins < finishing + min_rest and ends + min_rest > starting
                           for starting, finishing in assignments[employee_id]):
                        continue
                for skill_id in {cert.skill_id for cert in credentials[employee_id]
                                 if cert.valid_from <= day and (cert.valid_until is None or cert.valid_until >= last_day)}:
                    eligible[skill_id].append(employee_id)
            matched = match_coverage(rules, eligible, existing=saved)
            skills = {rule.skill_id: rule.skill for rule in rules}
            for employee_id, skill_id in matched.items():
                if employee_id in saved:
                    continue
                suggestions.append({'date': day, 'shift': shift, 'skill': skills[skill_id], 'employee': employees[employee_id]})
                assignments[employee_id].append((begins, ends))
                daily[employee_id][day] += net
                weekly[employee_id].update(parts)
            covered = Counter(matched.values())
            for rule in rules:
                if covered[rule.skill_id] < rule.minimum:
                    gaps.append({'date': day, 'shift': shift, 'skill': rule.skill,
                                 'missing': rule.minimum - covered[rule.skill_id],
                                 'reason': block_reason or 'No additional eligible employee found.'})
    return {'assignments': suggestions, 'gaps': gaps, 'has_rules': True}

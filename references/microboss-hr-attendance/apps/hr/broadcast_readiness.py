from collections import defaultdict
from datetime import timedelta

from django.utils import timezone

from .bangladesh_roster import shift_window
from .broadcast_models import BroadcastCertification, BroadcastShiftRequirement
from .models import DutyRoster, LeaveRequest, RosterDayOff


def match_coverage(requirements, eligible, existing=()):
    """Match each qualified employee to at most one required role in a shift."""
    slots = [rule.skill_id for rule in requirements
             for _ in range(min(rule.minimum, len(eligible.get(rule.skill_id, ()))))]
    matched = {}

    def assign(slot, seen, allowed=None):
        for employee_id in eligible.get(slots[slot], ()):
            if allowed is not None and employee_id not in allowed:
                continue
            if employee_id in seen:
                continue
            seen.add(employee_id)
            if employee_id not in matched or assign(matched[employee_id], seen, allowed):
                matched[employee_id] = slot
                return True
        return False

    if existing:
        for slot in range(len(slots)):
            assign(slot, set(), existing)
    filled = set(matched.values())
    for slot in range(len(slots)):
        if slot not in filled:
            assign(slot, set())
    return {employee_id: slots[slot] for employee_id, slot in matched.items()}


def weekly_readiness(start, end, minimum_rest_hours):
    requirements = defaultdict(list)
    rules = BroadcastShiftRequirement.objects.filter(shift__is_active=True).select_related('skill', 'shift')
    for rule in rules.order_by('shift__start_time', 'shift__name', 'skill__name'):
        requirements[rule.shift_id].append(rule)
    rosters = list(DutyRoster.objects.filter(
        date__range=(start - timedelta(days=2), end + timedelta(days=2)),
    ).select_related('employee', 'shift').order_by('date', 'shift__start_time', 'employee_id'))
    certifications = defaultdict(list)
    for item in BroadcastCertification.objects.filter(
        employee_id__in={row.employee_id for row in rosters}, valid_from__lte=end,
    ).order_by('employee_id'):
        if item.valid_until is None or item.valid_until >= start:
            certifications[item.employee_id].append(item)
    crews = defaultdict(list)
    unavailable = set(RosterDayOff.objects.filter(
        off_date__range=(start, end), employee__user__isnull=False,
    ).values_list('employee__user_id', 'off_date'))
    for leave in LeaveRequest.objects.filter(
        status=LeaveRequest.Status.APPROVED, duration_type='full',
        start_date__lte=end, end_date__gte=start,
    ).only('employee_id', 'start_date', 'end_date'):
        day = max(leave.start_date, start)
        while day <= min(leave.end_date, end):
            unavailable.add((leave.employee_id, day))
            day += timedelta(days=1)
    previous = {}
    rest_alerts = []
    flexible = []
    unavailable_assignments = []
    current_zone = timezone.get_current_timezone()
    for row in rosters:
        if start <= row.date <= end and row.employee.is_active:
            if (row.employee_id, row.date) in unavailable:
                unavailable_assignments.append(row)
            else:
                crews[row.date, row.shift_id].append(row)
        if row.shift.is_flexible_24h:
            if start <= row.date <= end:
                flexible.append(row)
            continue
        begins, finishes = shift_window(row, current_zone)
        prior = previous.get(row.employee_id)
        if prior:
            prior_end, prior_row = prior
            rest = (begins - prior_end).total_seconds() / 3600
            if rest < minimum_rest_hours and (start <= row.date <= end or start <= prior_row.date <= end):
                rest_alerts.append({'before': prior_row, 'after': row, 'hours': round(rest, 1), 'overlap': rest < 0})
        if not prior or finishes > prior[0]:
            previous[row.employee_id] = (finishes, row)

    gaps = []
    coverage_required = 0
    coverage_filled = 0
    for offset in range((end - start).days + 1):
        day = start + timedelta(days=offset)
        for shift_id, rules in requirements.items():
            eligible = defaultdict(list)
            for roster in crews[day, shift_id]:
                # A credential must also be valid after midnight for an overnight shift.
                final_day = day + timedelta(days=1) if roster.shift.end_time <= roster.shift.start_time else day
                skills = {item.skill_id for item in certifications[roster.employee_id]
                          if item.valid_from <= day and (item.valid_until is None or item.valid_until >= final_day)}
                for skill in skills:
                    eligible[skill].append(roster.employee_id)
            matched = defaultdict(int)
            for skill_id in match_coverage(rules, eligible).values():
                matched[skill_id] += 1
            for rule in rules:
                covered = matched[rule.skill_id]
                coverage_required += rule.minimum
                coverage_filled += covered
                if covered < rule.minimum:
                    gaps.append({'date': day, 'shift': rule.shift, 'skill': rule.skill,
                                 'covered': covered, 'required': rule.minimum})
    return {'gaps': gaps, 'rest_alerts': rest_alerts, 'flexible': flexible,
            'has_requirements': bool(requirements), 'unavailable_assignments': unavailable_assignments,
            'coverage_required': coverage_required, 'coverage_filled': coverage_filled}

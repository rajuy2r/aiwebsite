import csv
from datetime import date, time
from decimal import Decimal, InvalidOperation

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.accounts.models import User
from apps.hr.models import Attendance, AttendanceEmployee


def _duration_minutes(value):
    value = (value or '').strip()
    if not value:
        return None
    try:
        hours, minutes = value.split(':', 1)
        return max(0, int(hours) * 60 + int(minutes))
    except (ValueError, TypeError):
        return None


def _clock(value):
    value = (value or '').strip()
    if not value:
        return None
    try:
        parts = [int(x) for x in value.split(':')]
        return time(parts[0], parts[1], parts[2] if len(parts) > 2 else 0)
    except (ValueError, TypeError, IndexError):
        return None


def _work_day(value):
    try:
        return min(Decimal('1'), max(Decimal('0'), Decimal((value or '1').strip())))
    except (InvalidOperation, AttributeError):
        return Decimal('1')


class Command(BaseCommand):
    help = 'Import ZKTeco BioTime Total Time Card CSV rows into the attendance directory.'

    def add_arguments(self, parser):
        parser.add_argument('csv_file')
        parser.add_argument('--dry-run', action='store_true')

    def handle(self, *args, **options):
        path = options['csv_file']
        dry_run = options['dry_run']
        required = {'Employee ID', 'First Name', 'Department', 'Date', 'Clock In', 'Clock Out'}
        try:
            f = open(path, 'r', encoding='utf-8-sig', newline='')
        except OSError as exc:
            raise CommandError(f'Cannot open CSV: {exc}')
        with f:
            reader = csv.DictReader(f)
            missing = required - set(reader.fieldnames or [])
            if missing:
                raise CommandError('CSV is missing columns: ' + ', '.join(sorted(missing)))
            rows = list(reader)

        users_by_code = {}
        for user in User.objects.filter(office_id__isnull=False).exclude(office_id='').only('id', 'office_id'):
            users_by_code.setdefault(str(user.office_id).strip(), user)
        employee_rows = {}
        seen_days = set()
        valid_rows = []
        invalid = 0
        duplicate_rows = 0
        for raw in rows:
            code = (raw.get('Employee ID') or '').strip()
            name = (raw.get('First Name') or '').strip()
            department = (raw.get('Department') or '').strip()
            try:
                day = date.fromisoformat((raw.get('Date') or '').strip())
            except ValueError:
                invalid += 1
                continue
            if not code or len(code) > 32 or len(name) > 160:
                invalid += 1
                continue
            info = employee_rows.setdefault(code, {'name': f'Employee {code}', 'department': department[:120]})
            if name:
                info['name'] = name
            if department:
                info['department'] = department[:120]
            key = (code, day)
            if key in seen_days:
                duplicate_rows += 1
                continue
            seen_days.add(key)
            valid_rows.append((raw, code, day))

        if dry_run:
            self.stdout.write(self.style.WARNING(
                f'Dry run: {len(employee_rows)} employees, {len(valid_rows)} attendance rows, '
                f'{invalid} invalid rows, {duplicate_rows} duplicate rows. No data changed.'
            ))
            return

        employee_map = {}
        created_people = 0
        updated_people = 0
        inserted = 0
        skipped = 0
        with transaction.atomic():
            for code, info in employee_rows.items():
                person, created = AttendanceEmployee.objects.get_or_create(
                    employee_code=code,
                    defaults={'name': info['name'], 'department': info['department'],
                              'user': users_by_code.get(code), 'source': 'zkteco'},
                )
                if created:
                    created_people += 1
                else:
                    changed = []
                    for field, value in [('name', info['name']), ('department', info['department'])]:
                        if getattr(person, field) != value:
                            setattr(person, field, value)
                            changed.append(field)
                    if person.user_id is None and users_by_code.get(code):
                        person.user = users_by_code[code]
                        changed.append('user')
                    if changed:
                        person.save(update_fields=changed + ['updated_at'])
                        updated_people += 1
                employee_map[code] = person

            existing = set(Attendance.objects.filter(
                date__range=(min(day for _, _, day in valid_rows), max(day for _, _, day in valid_rows)),
                employee__employee_code__in=employee_map.keys(),
            ).values_list('employee__employee_code', 'date')) if valid_rows else set()

            batch = []
            for raw, code, day in valid_rows:
                if (code, day) in existing:
                    skipped += 1
                    continue
                existing.add((code, day))
                clock_in = _clock(raw.get('Clock In'))
                clock_out = _clock(raw.get('Clock Out'))
                break_minutes = _duration_minutes(raw.get('Break Duration'))
                duty_minutes = _duration_minutes(raw.get('Duty Duration'))
                if duty_minutes is None:
                    duty_minutes = 480
                worked_minutes = _duration_minutes(raw.get('Worked Hours'))
                if worked_minutes is None:
                    worked_minutes = _duration_minutes(raw.get('Total Hours')) or 0
                if clock_in and clock_out:
                    elapsed = (clock_out.hour * 60 + clock_out.minute - clock_in.hour * 60 - clock_in.minute) % 1440
                    total_minutes = max(0, elapsed - (break_minutes or 0))
                else:
                    total_minutes = worked_minutes
                batch.append(Attendance(
                    employee=employee_map[code], date=day,
                    department=(raw.get('Department') or '').strip()[:120],
                    timetable=(raw.get('Timetable') or '').strip()[:120],
                    # BioTime's exported Check In/Out columns are source report values;
                    # this file has no timetable names, so don't treat them as assigned shifts.
                    scheduled_check_in=None,
                    scheduled_check_out=None,
                    duty_duration_minutes=duty_minutes,
                    break_duration_minutes=break_minutes,
                    work_day=_work_day(raw.get('Work day')),
                    clock_in=clock_in, clock_out=clock_out,
                    clock_out_next_day=bool(clock_in and clock_out and clock_out < clock_in),
                    total_minutes=total_minutes,
                    source=Attendance.Source.ZKTECO,
                    note='Imported from ZKTeco BioTime CSV',
                    source_data={key: (value or '').strip() for key, value in raw.items()},
                ))
                if len(batch) >= 1000:
                    Attendance.objects.bulk_create(batch, batch_size=500)
                    inserted += len(batch)
                    batch = []
            if batch:
                Attendance.objects.bulk_create(batch, batch_size=500)
                inserted += len(batch)

        self.stdout.write(self.style.SUCCESS(
            f'Imported {inserted} attendance rows; skipped {skipped} existing rows; '
            f'employees added {created_people}, updated {updated_people}; '
            f'invalid rows {invalid}, duplicate source rows {duplicate_rows}.'
        ))

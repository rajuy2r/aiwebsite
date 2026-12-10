import uuid
from datetime import timedelta
from decimal import Decimal
from django.db import models
from django.conf import settings
from django.core.validators import MinValueValidator, MaxValueValidator
from .broadcast_models import BroadcastCertification, BroadcastShiftRequirement, BroadcastSkill


class Shift(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField('Shift Name', max_length=100)
    code = models.CharField('Code', max_length=10, unique=True)
    start_time = models.TimeField('Start Time')
    end_time = models.TimeField('End Time')
    duty_hours = models.DecimalField('Duty Hours', max_digits=4, decimal_places=1, default=8, validators=[MinValueValidator(0.5), MaxValueValidator(10)])
    break_duration_minutes = models.PositiveSmallIntegerField('Break Duration (minutes)', default=0)
    late_grace_minutes = models.PositiveSmallIntegerField('Late Grace (minutes)', default=0)
    is_flexible_24h = models.BooleanField('Flexible 24-hour shift', default=False)
    is_active = models.BooleanField('Active', default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Shift'
        verbose_name_plural = 'Shifts'
        ordering = ['start_time']

    def __str__(self):
        if self.is_flexible_24h:
            return f'{self.name} (flexible 24h)'
        return f'{self.name} ({self.start_time:%H:%M}–{self.end_time:%H:%M})'


class AttendanceEmployee(models.Model):
    """Directory identity imported from a time clock; does not create a CMS login."""
    class Weekday(models.IntegerChoices):
        MONDAY = 0, 'Monday'
        TUESDAY = 1, 'Tuesday'
        WEDNESDAY = 2, 'Wednesday'
        THURSDAY = 3, 'Thursday'
        FRIDAY = 4, 'Friday'
        SATURDAY = 5, 'Saturday'
        SUNDAY = 6, 'Sunday'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    employee_code = models.CharField(max_length=32, unique=True)
    name = models.CharField(max_length=160)
    department = models.CharField(max_length=120, blank=True, db_index=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='attendance_identity')
    source = models.CharField(max_length=20, default='zkteco')
    weekly_day_off = models.PositiveSmallIntegerField(choices=Weekday.choices, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name', 'employee_code']
        verbose_name = 'Attendance Employee'
        verbose_name_plural = 'Attendance Employees'

    @property
    def office_id(self):
        return self.employee_code

    @property
    def full_name(self):
        return self.name

    def __str__(self):
        return f'{self.employee_code} · {self.name}'


class RosterDayOff(models.Model):
    employee = models.ForeignKey(AttendanceEmployee, on_delete=models.CASCADE, related_name='roster_days_off')
    week_start = models.DateField(editable=False, db_index=True)
    off_date = models.DateField()

    class Meta:
        ordering = ['off_date', 'employee__employee_code']
        constraints = [models.UniqueConstraint(fields=['employee', 'week_start'], name='hr_one_day_off_per_roster_week')]

    def save(self, *args, **kwargs):
        self.week_start = self.off_date - timedelta(days=self.off_date.weekday())
        super().save(*args, **kwargs)


class Attendance(models.Model):
    """Manually transcribed total-time-card row from ZKTeco or another source."""
    class Source(models.TextChoices):
        MANUAL = 'manual', 'Manual entry'
        ZKTECO = 'zkteco', 'ZKTeco transcription'
        IMPORT = 'import', 'CSV import'
        LEAVE = 'leave', 'Approved leave'
        COMP_OFF = 'comp_off', 'Compensatory holiday'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    employee = models.ForeignKey('hr.AttendanceEmployee', on_delete=models.CASCADE, related_name='attendance_records')
    date = models.DateField(db_index=True)
    department = models.CharField(max_length=120, blank=True, db_index=True)
    shift = models.ForeignKey('hr.Shift', on_delete=models.SET_NULL, null=True, blank=True, related_name='attendance_records')
    timetable = models.CharField(max_length=120, blank=True)
    scheduled_check_in = models.TimeField(null=True, blank=True)
    scheduled_check_out = models.TimeField(null=True, blank=True)
    duty_duration_minutes = models.PositiveSmallIntegerField(default=0)
    late_grace_minutes = models.PositiveSmallIntegerField(default=0)
    break_duration_minutes = models.PositiveSmallIntegerField(null=True, blank=True)
    work_day = models.DecimalField(max_digits=2, decimal_places=1, default=1, validators=[MinValueValidator(0), MaxValueValidator(1)])
    clock_in = models.TimeField(null=True, blank=True)
    clock_out = models.TimeField(null=True, blank=True)
    clock_out_next_day = models.BooleanField(default=False)
    total_minutes = models.PositiveSmallIntegerField(default=0)
    source = models.CharField(max_length=12, choices=Source.choices, default=Source.MANUAL)
    leave_request = models.ForeignKey('hr.LeaveRequest', null=True, blank=True, on_delete=models.SET_NULL, related_name='attendance_records')
    compensatory_holiday = models.ForeignKey('hr.CompensatoryHoliday', null=True, blank=True, on_delete=models.SET_NULL, related_name='attendance_records')
    note = models.CharField(max_length=300, blank=True)
    source_data = models.JSONField(default=dict, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='created_attendance_records')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Attendance Record'
        verbose_name_plural = 'Attendance Records'
        ordering = ['-date', 'employee__name']
        constraints = [models.UniqueConstraint(fields=['employee', 'date'], name='hr_attendance_employee_date_uniq')]
        indexes = [models.Index(fields=['date', 'department'], name='hr_attend_date_dep_4ca0c4_idx'), models.Index(fields=['employee', 'date'], name='hr_attend_employee_3ee32c_idx')]

    def save(self, *args, **kwargs):
        if self.shift_id:
            self.timetable = self.shift.name
            self.scheduled_check_in = None if self.shift.is_flexible_24h else self.shift.start_time
            self.scheduled_check_out = None if self.shift.is_flexible_24h else self.shift.end_time
            self.duty_duration_minutes = int(Decimal(self.shift.duty_hours) * 60)
            self.late_grace_minutes = self.shift.late_grace_minutes
        elif self.scheduled_check_in and self.scheduled_check_out:
            start = self.scheduled_check_in.hour * 60 + self.scheduled_check_in.minute
            end = self.scheduled_check_out.hour * 60 + self.scheduled_check_out.minute
            self.duty_duration_minutes = max(0, (end - start) % (24 * 60) - self.effective_break_minutes)
        if self.clock_in and self.clock_out:
            start = self.clock_in.hour * 60 + self.clock_in.minute
            end = self.clock_out.hour * 60 + self.clock_out.minute
            self.clock_out_next_day = self.clock_out_next_day or end < start
            elapsed = end - start + (24 * 60 if self.clock_out_next_day else 0)
            self.total_minutes = max(0, elapsed - self.effective_break_minutes)
        super().save(*args, **kwargs)

    @property
    def weekday(self):
        return self.date.strftime('%A')

    @staticmethod
    def format_minutes(value):
        return f'{value // 60:02d}:{value % 60:02d}'

    @property
    def duty_duration_display(self):
        return self.format_minutes(self.duty_duration_minutes)

    @property
    def effective_break_minutes(self):
        if self.break_duration_minutes is not None:
            return self.break_duration_minutes
        return self.shift.break_duration_minutes if self.shift_id else 0

    @property
    def break_duration_display(self):
        return self.format_minutes(self.effective_break_minutes)

    @property
    def total_hours_display(self):
        return self.format_minutes(self.total_minutes)

    @property
    def variance_minutes(self):
        expected = self.__dict__.get('_effective_duty_minutes', self.duty_duration_minutes)
        return self.total_minutes - expected

    @property
    def effective_duty_display(self):
        return self.format_minutes(self.__dict__.get('_effective_duty_minutes', self.duty_duration_minutes))

    @property
    def variance_display(self):
        value = abs(self.variance_minutes)
        return ('+' if self.variance_minutes > 0 else '-' if self.variance_minutes < 0 else '') + self.format_minutes(value)

    @property
    def overtime_minutes(self):
        return max(0, self.variance_minutes)

    @property
    def overtime_display(self):
        return self.format_minutes(self.overtime_minutes)

    @property
    def short_minutes(self):
        return max(0, -self.variance_minutes)

    @property
    def short_display(self):
        return self.format_minutes(self.short_minutes)

    @property
    def report_status(self):
        status = getattr(self, '_report_status', '')
        if status:
            return status
        if self.compensatory_holiday_id or self.source == self.Source.COMP_OFF:
            return 'Alternative holiday'
        if self.leave_request_id or self.source == self.Source.LEAVE:
            return 'Approved leave'
        if self.short_minutes:
            return f'Short {self.short_display}'
        if self.overtime_minutes:
            return 'Overtime'
        return 'On target'

    @property
    def late_minutes(self):
        if self.shift_id and self.shift.is_flexible_24h:
            return 0
        expected = self.shift.start_time if self.shift_id else self.scheduled_check_in
        if not expected or not self.clock_in:
            return 0
        scheduled = expected.hour * 60 + expected.minute
        actual = self.clock_in.hour * 60 + self.clock_in.minute
        difference = (actual - scheduled) % (24 * 60)
        if difference > 12 * 60:
            return 0
        return max(0, difference - self.late_grace_minutes)

    def __str__(self):
        return f'{self.employee.full_name} – {self.date} ({self.total_hours_display})'


class SalaryProfile(models.Model):
    employee = models.OneToOneField('hr.AttendanceEmployee', on_delete=models.CASCADE, related_name='salary_profile')
    basic_salary = models.DecimalField(max_digits=12, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    dearness_allowance = models.DecimalField(max_digits=12, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    ad_hoc_interim = models.DecimalField(max_digits=12, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    other_monthly_allowances = models.DecimalField(max_digits=12, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    wage_category = models.CharField(max_length=160, blank=True, help_text='Sector and grade/category used for the applicable minimum wage gazette.')
    minimum_wage_reference = models.DecimalField(max_digits=12, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    is_active = models.BooleanField(default=True, db_index=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='updated_salary_profiles')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def monthly_fixed_salary(self):
        return self.basic_salary + self.dearness_allowance + self.ad_hoc_interim + self.other_monthly_allowances

    @property
    def overtime_eligible_salary(self):
        return self.basic_salary + self.dearness_allowance + self.ad_hoc_interim

    def __str__(self):
        return f'{self.employee.name} — ৳{self.monthly_fixed_salary}'


class PayrollStatement(models.Model):
    employee = models.ForeignKey('hr.AttendanceEmployee', on_delete=models.CASCADE, related_name='payroll_statements')
    year = models.PositiveSmallIntegerField()
    month = models.PositiveSmallIntegerField()
    basic_salary = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    dearness_allowance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    ad_hoc_interim = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    other_monthly_allowances = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    overtime_minutes = models.PositiveIntegerField(default=0)
    overtime_pay = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    bonus = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    other_additions = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    deductions = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    net_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    wage_category = models.CharField(max_length=160, blank=True)
    minimum_wage_reference = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    note = models.CharField(max_length=500, blank=True)
    is_final = models.BooleanField(default=False)
    prepared_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='prepared_payroll_statements')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-year', '-month', 'employee__name']
        constraints = [models.UniqueConstraint(fields=['employee', 'year', 'month'], name='hr_payroll_employee_period_uniq')]
        indexes = [models.Index(fields=['year', 'month'], name='hr_payroll_period_idx')]

    @property
    def fixed_salary_total(self):
        return self.basic_salary + self.dearness_allowance + self.ad_hoc_interim + self.other_monthly_allowances

    @property
    def overtime_hours(self):
        return Decimal(self.overtime_minutes) / Decimal(60)

    def save(self, *args, **kwargs):
        eligible = self.basic_salary + self.dearness_allowance + self.ad_hoc_interim
        self.overtime_pay = ((eligible * Decimal(2) / Decimal(208)) * self.overtime_hours).quantize(Decimal('0.01'))
        self.net_amount = (self.fixed_salary_total + self.overtime_pay + self.bonus + self.other_additions - self.deductions).quantize(Decimal('0.01'))
        super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.employee.name} — {self.year}-{self.month:02d}'


class ShiftChangeRequest(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        APPROVED = 'approved', 'Approved'
        REJECTED = 'rejected', 'Rejected'
        CANCELLED = 'cancelled', 'Cancelled'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    employee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='shift_change_requests')
    date = models.DateField(db_index=True)
    current_shift = models.ForeignKey(Shift, on_delete=models.SET_NULL, null=True, blank=True, related_name='change_requests_from')
    requested_shift = models.ForeignKey(Shift, on_delete=models.PROTECT, related_name='change_requests_to')
    reason = models.TextField()
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING, db_index=True)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='reviewed_shift_change_requests')
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['date', 'status'], name='hr_shiftchange_date_status_idx')]

    def __str__(self):
        return f'{self.employee.full_name} – {self.date}: {self.requested_shift.name} ({self.status})'


class DutyRoster(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    employee = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        related_name='duty_rosters', verbose_name='Employee',
    )
    date = models.DateField('Date', db_index=True)
    shift = models.ForeignKey(
        Shift, on_delete=models.PROTECT,
        related_name='rosters', verbose_name='Shift',
    )
    note = models.CharField('Note', max_length=500, blank=True)
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name='assigned_rosters',
        verbose_name='Assigned By',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Duty Roster'
        verbose_name_plural = 'Duty Rosters'
        unique_together = ['employee', 'date', 'shift']
        indexes = [
            models.Index(fields=['date', 'shift']),
        ]
        ordering = ['-date', 'employee']

    def __str__(self):
        return f'{self.employee.full_name} – {self.date} ({self.shift.name})'


class LeaveType(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField('Leave Type', max_length=100)
    code = models.CharField('Code', max_length=20, unique=True)
    days_per_year = models.PositiveSmallIntegerField('Days Per Year', default=0)
    carry_forward = models.BooleanField('Carry Forward', default=False)
    accrual_work_days = models.PositiveSmallIntegerField('Work Days Per Earned Day', default=0, help_text='0 for fixed yearly entitlement; e.g. 18 means 1 day per 18 days worked.')
    carry_forward_cap = models.PositiveSmallIntegerField('Carry Forward Cap', default=60)
    requires_medical_certificate = models.BooleanField('Medical Certificate Required', default=False)
    requires_approval = models.BooleanField('Requires Approval', default=True)
    is_active = models.BooleanField('Active', default=True, db_index=True)
    sort_order = models.PositiveSmallIntegerField('Sort Order', default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Leave Type'
        verbose_name_plural = 'Leave Types'
        ordering = ['sort_order']

    def __str__(self):
        return f'{self.name} ({self.days_per_year} days)'


class LeaveRequest(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        RECOMMENDED = 'recommended', 'Recommended'
        APPROVED = 'approved', 'Approved'
        REJECTED = 'rejected', 'Rejected'
        CANCELLED = 'cancelled', 'Cancelled'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    employee = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        related_name='leave_requests', verbose_name='Employee',
    )
    leave_type = models.ForeignKey(
        LeaveType, on_delete=models.PROTECT,
        related_name='leave_requests', verbose_name='Leave Type',
    )
    start_date = models.DateField('Start Date', db_index=True)
    end_date = models.DateField('End Date')
    total_days = models.DecimalField('Total Days', max_digits=6, decimal_places=2, editable=False)
    reason = models.TextField('Reason')
    status = models.CharField(
        'Status', max_length=20,
        choices=Status.choices, default=Status.PENDING, db_index=True,
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name='approved_leave_requests',
        verbose_name='Approved By',
    )
    approved_at = models.DateTimeField('Approved At', null=True, blank=True)
    rejection_reason = models.TextField('Rejection Reason', blank=True)
    duration_type = models.CharField('Duration Type', max_length=12, choices=[('full', 'Full day'), ('half', 'Half day'), ('hourly', 'Hourly')], default='full')
    payment_status = models.CharField('Payment', max_length=12, choices=[('with_pay', 'With pay'), ('without_pay', 'Without pay')], default='with_pay')
    hours = models.DecimalField('Hours', max_digits=4, decimal_places=1, null=True, blank=True)
    leave_address = models.CharField('Address During Leave', max_length=300, blank=True)
    contact_no = models.CharField('Contact Number', max_length=40, blank=True)
    comments = models.TextField('Additional Comments', blank=True)
    medical_certificate = models.FileField('Medical Certificate', upload_to='leave_certificates/%Y/%m/', null=True, blank=True)
    recommender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='leave_recommendations', verbose_name='Recommend By')
    recommended_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='recommended_leave_requests', verbose_name='Recommended By')
    recommended_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name='hr_leaverequest_created',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name='hr_leaverequest_updated',
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Leave Request'
        verbose_name_plural = 'Leave Requests'
        indexes = [
            models.Index(fields=['employee', 'status']),
            models.Index(fields=['start_date', 'end_date']),
        ]
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        duration = Decimal((self.end_date - self.start_date).days + 1)
        if self.duration_type == 'half':
            duration = Decimal('0.5')
        elif self.duration_type == 'hourly':
            duration = (self.hours or Decimal('0')) / Decimal('8')
        self.total_days = duration
        super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.employee.full_name} – {self.leave_type.name} ({self.start_date}–{self.end_date})'


class LeaveBalance(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    employee = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        related_name='leave_balances', verbose_name='Employee',
    )
    leave_type = models.ForeignKey(
        LeaveType, on_delete=models.PROTECT,
        related_name='balances', verbose_name='Leave Type',
    )
    year = models.PositiveSmallIntegerField(
        'Year', db_index=True,
        validators=[MinValueValidator(2020), MaxValueValidator(2099)],
    )
    total_days = models.DecimalField('Total Days', max_digits=6, decimal_places=2)
    used_days = models.DecimalField('Used Days', max_digits=6, decimal_places=2, default=0)
    carried_days = models.DecimalField('Carry Over Days', max_digits=6, decimal_places=2, default=0)
    encashed_days = models.DecimalField('Encashed Days', max_digits=6, decimal_places=2, default=0)
    days_worked = models.PositiveIntegerField('Days Worked', default=0)

    class Meta:
        verbose_name = 'Leave Balance'
        verbose_name_plural = 'Leave Balances'
        unique_together = ['employee', 'leave_type', 'year']
        ordering = ['employee', 'leave_type']

    @property
    def remaining_days(self):
        return self.total_days - self.used_days - self.encashed_days

    def __str__(self):
        return f'{self.employee.full_name} – {self.leave_type.name} {self.year}: {self.remaining_days}/{self.total_days}'


class CompensatoryHoliday(models.Model):
    """One alternative day off earned by working on a rostered day off."""
    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending review'
        APPROVED = 'approved', 'Approved / available'
        REJECTED = 'rejected', 'Rejected'
        USED = 'used', 'Taken'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    employee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='compensatory_holidays')
    worked_on_date = models.DateField(db_index=True)
    requested_date = models.DateField(db_index=True)
    reason = models.TextField(blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING, db_index=True)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='reviewed_compensatory_holidays')
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [models.UniqueConstraint(fields=['employee', 'worked_on_date'], name='hr_compoff_employee_workdate_uniq')]
        indexes = [models.Index(fields=['employee', 'status'], name='hr_compoff_employee_status_idx')]

    def __str__(self):
        return f'{self.employee.full_name}: {self.worked_on_date} → {self.requested_date} ({self.status})'

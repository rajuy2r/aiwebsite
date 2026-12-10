from django.contrib import admin
from .broadcast_models import BroadcastCertification, BroadcastShiftRequirement, BroadcastSkill
from .models import Shift, DutyRoster, Attendance, AttendanceEmployee, ShiftChangeRequest, SalaryProfile, PayrollStatement, LeaveType, LeaveRequest, LeaveBalance

admin.site.register(BroadcastSkill)


@admin.register(BroadcastCertification)
class BroadcastCertificationAdmin(admin.ModelAdmin):
    list_display = ['employee', 'skill', 'valid_from', 'valid_until']
    list_filter = ['skill']
    search_fields = ['employee__full_name', 'employee__office_id', 'skill__name']


@admin.register(BroadcastShiftRequirement)
class BroadcastShiftRequirementAdmin(admin.ModelAdmin):
    list_display = ['shift', 'skill', 'minimum']
    list_filter = ['shift', 'skill']


@admin.register(Shift)
class ShiftAdmin(admin.ModelAdmin):
    list_display = ['name', 'code', 'start_time', 'end_time', 'duty_hours', 'is_flexible_24h', 'break_duration_minutes', 'late_grace_minutes', 'is_active']
    list_filter = ['is_active']


@admin.register(DutyRoster)
class DutyRosterAdmin(admin.ModelAdmin):
    list_display = ['employee', 'date', 'shift', 'note']
    list_filter = ['date', 'shift']
    search_fields = ['employee__full_name', 'employee__username']


@admin.register(Attendance)
class AttendanceAdmin(admin.ModelAdmin):
    list_display = ['employee', 'date', 'department', 'timetable', 'clock_in', 'clock_out', 'work_day', 'total_hours_display', 'source']
    list_filter = ['date', 'department', 'source']
    search_fields = ['employee__name', 'employee__employee_code', 'department']
    date_hierarchy = 'date'


@admin.register(AttendanceEmployee)
class AttendanceEmployeeAdmin(admin.ModelAdmin):
    list_display = ['employee_code', 'name', 'department', 'user', 'source']
    list_filter = ['department', 'source']
    search_fields = ['employee_code', 'name', 'department', 'user__full_name', 'user__office_id']


@admin.register(ShiftChangeRequest)
class ShiftChangeRequestAdmin(admin.ModelAdmin):
    list_display = ['employee', 'date', 'current_shift', 'requested_shift', 'status', 'reviewed_by']
    list_filter = ['status', 'date', 'requested_shift']
    search_fields = ['employee__full_name', 'employee__office_id']


@admin.register(SalaryProfile)
class SalaryProfileAdmin(admin.ModelAdmin):
    list_display = ['employee', 'basic_salary', 'dearness_allowance', 'ad_hoc_interim', 'other_monthly_allowances', 'is_active']
    list_filter = ['is_active', 'wage_category']
    search_fields = ['employee__name', 'employee__employee_code', 'employee__user__full_name', 'employee__user__office_id']


@admin.register(PayrollStatement)
class PayrollStatementAdmin(admin.ModelAdmin):
    list_display = ['employee', 'year', 'month', 'overtime_minutes', 'overtime_pay', 'net_amount', 'is_final']
    list_filter = ['year', 'month', 'is_final']
    search_fields = ['employee__name', 'employee__employee_code', 'employee__user__full_name']


@admin.register(LeaveType)
class LeaveTypeAdmin(admin.ModelAdmin):
    list_display = ['name', 'code', 'days_per_year', 'carry_forward', 'requires_approval', 'is_active']
    list_filter = ['is_active', 'carry_forward']


@admin.register(LeaveRequest)
class LeaveRequestAdmin(admin.ModelAdmin):
    list_display = ['employee', 'leave_type', 'start_date', 'end_date', 'total_days', 'status']
    list_filter = ['status', 'leave_type']
    search_fields = ['employee__full_name', 'employee__username']
    date_hierarchy = 'start_date'


@admin.register(LeaveBalance)
class LeaveBalanceAdmin(admin.ModelAdmin):
    list_display = ['employee', 'leave_type', 'year', 'total_days', 'used_days', 'remaining_days']
    list_filter = ['year', 'leave_type']
    search_fields = ['employee__full_name', 'employee__username']

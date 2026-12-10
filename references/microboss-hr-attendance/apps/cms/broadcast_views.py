from datetime import date, timedelta

from django import forms
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpResponseBadRequest, HttpResponseForbidden
from django.shortcuts import redirect
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from apps.accounts.models import User
from apps.hr.bangladesh_roster import COVERAGE_PROFILES, bangladesh_workload
from apps.hr.broadcast_draft import draft_broadcast_roster
from apps.hr.broadcast_models import BroadcastCertification, BroadcastShiftRequirement, BroadcastSkill
from apps.hr.broadcast_readiness import weekly_readiness
from apps.hr.models import Shift
from .views import _tab_response


def date_picker():
    return forms.DateInput(attrs={'type': 'date'})


class SkillForm(forms.ModelForm):
    class Meta:
        model = BroadcastSkill
        fields = ['name']


class CertificationForm(forms.ModelForm):
    class Meta:
        model = BroadcastCertification
        fields = ['employee', 'skill', 'valid_from', 'valid_until']
        widgets = {'valid_from': date_picker(), 'valid_until': date_picker()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['employee'].queryset = User.objects.filter(is_active=True).order_by('full_name')


class RequirementForm(forms.ModelForm):
    class Meta:
        model = BroadcastShiftRequirement
        fields = ['shift', 'skill', 'minimum']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['shift'].queryset = Shift.objects.filter(is_active=True, is_flexible_24h=False)


class StarterCoverageForm(forms.Form):
    profile = forms.ChoiceField(choices=[(key, profile[0]) for key, profile in COVERAGE_PROFILES.items()])
    shift = forms.ModelChoiceField(queryset=Shift.objects.filter(is_active=True, is_flexible_24h=False))

    @transaction.atomic
    def apply(self):
        _, roles = COVERAGE_PROFILES[self.cleaned_data['profile']]
        for name in roles:
            skill, _ = BroadcastSkill.objects.get_or_create(name=name)
            BroadcastShiftRequirement.objects.get_or_create(shift=self.cleaned_data['shift'], skill=skill)


@login_required
@require_http_methods(['GET', 'POST'])
def readiness(request):
    user = request.user
    can_generate_draft = user.is_admin or user.has_perm('hr.generate_broadcast_draft')
    can_manage_setup = user.is_admin or user.has_perm('hr.manage_broadcast_setup')
    can_view = can_generate_draft or can_manage_setup or user.has_perm('hr.view_broadcast_readiness')
    if not user.is_active or not can_view:
        return HttpResponseForbidden()
    params = request.POST if request.method == 'POST' else request.GET
    today = timezone.localdate()
    try:
        selected = date.fromisoformat(params.get('week', ''))
        if not 1900 <= selected.year < 9999:
            raise ValueError
    except ValueError:
        selected = today
    monday = selected - timedelta(days=selected.weekday())
    sunday = monday + timedelta(days=6)
    flow = request.POST.get('action')
    form_classes = {'skill': SkillForm, 'certification': CertificationForm, 'requirement': RequirementForm}
    if request.method == 'POST':
        if flow == 'draft':
            if not can_generate_draft:
                return HttpResponseForbidden()
        elif flow in ('starter', *form_classes):
            if not can_manage_setup:
                return HttpResponseForbidden()
        else:
            return HttpResponseBadRequest('Choose a valid Broadcast Readiness action.')
    starter = StarterCoverageForm(request.POST if flow == 'starter' else None, prefix='starter')
    if flow == 'starter' and starter.is_valid():
        starter.apply()
        return redirect(f'{request.path}?week={monday.isoformat()}#broadcast-starter')
    config_forms = {name: form(request.POST if flow == name else None, prefix=name)
                    for name, form in form_classes.items()}
    if flow in config_forms and config_forms[flow].is_valid():
        config_forms[flow].save()
        return redirect(f'{request.path}?week={monday.isoformat()}#broadcast-{flow}')

    minimum_rest = getattr(settings, 'BROADCAST_MIN_REST_HOURS', 11)
    draft = draft_broadcast_roster(monday, sunday, minimum_rest) if flow == 'draft' else None
    roster = weekly_readiness(monday, sunday, minimum_rest)
    hours = bangladesh_workload(monday, sunday)
    filled, required = roster['coverage_filled'], roster['coverage_required']
    return _tab_response(request, 'cms/broadcast_readiness.html', {
        **roster,
        **hours,
        'coverage_percent': 100 * filled // required if required else None,
        'missing_positions': required - filled,
        'shift_conflict_count': len(roster['rest_alerts']) + len(roster['unavailable_assignments']),
        'hours_alert_count': len(hours['daily_hours_alerts']) + len(hours['weekly_hours_alerts']),
        'start': monday, 'end': sunday, 'minimum_rest': minimum_rest,
        'previous_week': monday - timedelta(days=7),
        'next_week': monday + timedelta(days=7),
        'this_week': today - timedelta(days=today.weekday()),
        'config_forms': config_forms,
        'starter_form': starter,
        'roster_draft': draft,
        'can_generate_draft': can_generate_draft,
        'can_manage_setup': can_manage_setup,
        'rules': BroadcastShiftRequirement.objects.select_related('skill', 'shift').order_by('shift__name', 'skill__name'),
    })

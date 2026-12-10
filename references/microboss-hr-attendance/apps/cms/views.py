import csv
import io
import json
import logging
from decimal import Decimal, InvalidOperation
import calendar
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from urllib.parse import urlencode
from zipfile import ZIP_DEFLATED, ZipFile
from django.shortcuts import render, get_object_or_404, redirect
from django.template.loader import render_to_string
from django.urls import reverse
from django.contrib.auth import login as auth_login, update_session_auth_hash
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.core.cache import cache
from django.core.mail import send_mail
from django.utils import timezone
from django.utils.text import slugify
from django.db.models import Count, Q, Sum
from django.db import IntegrityError, transaction
from django.http import HttpResponse
from django.views.decorators.http import require_POST
from apps.accounts.models import User, UserSession
from apps.content.models import ContentEntry, ContentDeletion
from apps.assignments.models import Assignment
from apps.scripts.models import Script, ScriptEditHistory
from apps.sponsors.models import Sponsor
from apps.notices.models import Notice
from apps.analytics.services import get_dashboard_data
from apps.reports.models import ReportConfig
from apps.reports.report_engine import ReportEngine
from apps.reports.pdf_utils import render_to_pdf_response
from apps.reports.attendance_pdf import attendance_pdf_response
from apps.hr.models import Shift, DutyRoster, Attendance, AttendanceEmployee, RosterDayOff, ShiftChangeRequest, SalaryProfile, PayrollStatement, LeaveType, LeaveRequest, LeaveBalance, CompensatoryHoliday
from apps.hr.services import sync_approved_leave_attendance, clear_leave_attendance, recalculate_leave_balance, sync_compensatory_holiday_attendance, refresh_compensatory_usage

logger = logging.getLogger(__name__)

PLATFORMS = [
    {'key': 'fb', 'label': 'Facebook', 'color': '#3B82F6'},
    {'key': 'yt', 'label': 'YouTube', 'color': '#EF4444'},
    {'key': 'ig', 'label': 'Instagram', 'color': 'linear-gradient(135deg,#F58529,#DD2A7B,#8134AF)'},
    {'key': 'tt', 'label': 'TikTok', 'color': '#000000'},
    {'key': 'linkedin', 'label': 'LinkedIn', 'color': '#0A66C2'},
    {'key': 'threads', 'label': 'Threads', 'color': '#111827'},
    {'key': 'bsky', 'label': 'Bluesky', 'color': '#1185FE'},
    {'key': 'dm', 'label': 'Dailymotion', 'color': '#00A0DE'},
    {'key': 'reddit', 'label': 'Reddit', 'color': '#FF4500'},
]


def _is_htmx(request):
    return request.headers.get('HX-Request') == 'true'


def _tab_response(request, template, ctx):
    return _htmx_response(request, template, ctx)


def _is_owner_or_admin(user, obj):
    if user.is_admin or user.is_superuser:
        return True
    for fk in ('member_id', 'writer_id', 'user_id'):
        if hasattr(obj, fk) and str(getattr(obj, fk)) == str(user.id):
            return True
    return False


def _today_str():
    return timezone.now().strftime('%Y-%m-%d')


def _csv_response(filename, header, rows):
    response = HttpResponse(content_type='text/csv; charset=utf-8-sig')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    writer = csv.writer(response)
    writer.writerow(header)
    for row in rows:
        writer.writerow(row)
    return response


def _toast_response(msg, redirect_url, type='success'):
    resp = HttpResponse()
    resp['HX-Trigger'] = json.dumps({
        'cms-toast': {'message': msg, 'type': type}
    })
    if redirect_url:
        resp['HX-Location'] = json.dumps({
            "path": redirect_url,
            "target": "#tab-content"
        })
    return resp


def _htmx_response(request, template, ctx=None, msg=None, msg_type='success', redirect_url=None):
    ctx = ctx or {}
    ctx['user'] = request.user
    if _is_htmx(request):
        resp = render(request, template, ctx)
        if msg:
            resp['HX-Trigger'] = json.dumps({
                'cms-toast': {'message': msg, 'type': msg_type}
            })
        if redirect_url:
            resp['HX-Redirect'] = redirect_url
        return resp
    tab_html = render(request, template, ctx).content.decode('utf-8')
    ctx['tab_content_rendered'] = tab_html
    resp = render(request, 'cms/dashboard.html', ctx)
    if msg:
        resp['HX-Trigger'] = json.dumps({
            'cms-toast': {'message': msg, 'type': msg_type}
        })
    if redirect_url:
        resp['HX-Redirect'] = redirect_url
    return resp


def custom_404(request, exception):
    return render(request, '404.html', {
        'exception': exception,
        'user': request.user,
    }, status=404)


def _bengali_month(m):
    months = ['January', 'February', 'March', 'April', 'May', 'June',
              'July', 'August', 'September', 'October', 'November', 'December']
    return months[int(m) - 1]


def cms_register(request):
    from apps.accounts.utils.config import get_config
    if request.user.is_authenticated:
        return redirect('cms:cms-dashboard')
    reg_enabled = get_config('registration_enabled', '1')
    if reg_enabled != '1':
        reg_message = get_config('registration_message', 'Registration is currently closed.')
        return render(request, 'registration/cms_login.html', {
            'register_error': reg_message,
        })
    if request.method == 'POST':
        username = request.POST.get('username', '').strip()
        password = request.POST.get('password', '')
        full_name = request.POST.get('full_name', '').strip()
        office_id = request.POST.get('office_id', '').strip()
        designation = request.POST.get('designation', '').strip()
        email = request.POST.get('email', '').strip()
        phone = request.POST.get('phone', '').strip()
        blood_group = request.POST.get('blood_group', 'B+')

        if not all([username, password, full_name, office_id, designation, email, phone]):
            return render(request, 'registration/cms_login.html', {
                'register_error': 'Please fill in all required fields.',
            })
        if len(password) < 4:
            return render(request, 'registration/cms_login.html', {
                'register_error': 'Password must be at least 4 characters.',
            })
        if User.objects.filter(username=username).exists():
            return render(request, 'registration/cms_login.html', {
                'register_error': 'This username is already taken.',
            })
        if User.objects.filter(office_id=office_id).exists():
            return render(request, 'registration/cms_login.html', {
                'register_error': 'This Office ID is already registered.',
            })
        if User.objects.filter(email=email).exists():
            return render(request, 'registration/cms_login.html', {
                'register_error': 'This email address is already registered.',
            })

        User.objects.create_user(
            username=username, password=password,
            full_name=full_name, office_id=office_id,
            designation=designation, email=email,
            phone=phone, blood_group=blood_group,
            is_active=False, pending_approval=True,
        )
        return render(request, 'registration/cms_login.html', {
            'registered': True,
        })
    return render(request, 'registration/cms_login.html')


def cms_login(request):
    if request.user.is_authenticated:
        return redirect('cms:cms-dashboard')
    if request.method == 'POST':
        identifier = request.POST.get('identifier', '')
        password = request.POST.get('password', '')
        user = None
        for field in ['username', 'email', 'office_id']:
            try:
                u = User.objects.get(**{field: identifier})
                if u.check_password(password):
                    user = u
                    break
            except User.DoesNotExist:
                continue
        if user and user.is_active:
            auth_login(request, user)
            next_url = request.POST.get('next', '')
            if next_url and next_url.startswith('/') and '//' not in next_url.lstrip('/'):
                return redirect(next_url)
            return redirect('cms:cms-dashboard')
        return render(request, 'registration/cms_login.html', {
            'form': type('obj', (object,), {'errors': True})(),
        })
    return render(request, 'registration/cms_login.html')


@login_required
def cms_change_password(request):
    if not request.user.must_change_password:
        return redirect('cms:cms-dashboard')
    errors = []
    if request.method == 'POST':
        current_password = request.POST.get('current_password', '')
        password = request.POST.get('password', '')
        password_confirm = request.POST.get('password_confirm', '')
        if not request.user.check_password(current_password):
            errors.append('বর্তমান পাসওয়ার্ডটি সঠিক নয়।')
        elif password != password_confirm:
            errors.append('নতুন পাসওয়ার্ড দুটি মিলছে না।')
        else:
            try:
                validate_password(password, request.user)
            except ValidationError as exc:
                errors.extend(exc.messages)
            if not errors:
                request.user.set_password(password)
                request.user.must_change_password = False
                request.user.save(update_fields=['password', 'must_change_password'])
                update_session_auth_hash(request, request.user)
                return redirect('cms:cms-dashboard')
    return render(request, 'registration/change_password.html', {'errors': errors})


def _dashboard_context(period='month', request=None):
    today = timezone.now()
    analytics = get_dashboard_data(period=period)
    entries = ContentEntry.objects.filter(deleted_at__isnull=True)
    today_entries = entries.filter(entry_date=today.date())
    from apps.analytics.services import AnalyticsService
    svc = AnalyticsService()
    kpi = analytics['kpi']
    kpi['active_sessions'] = svc.session_metrics()['active_sessions']

    is_winner = False
    if request and request.user.is_authenticated:
        top_user = User.objects.filter(is_active=True).annotate(
            entry_count=Count('content_entries', filter=Q(content_entries__deleted_at__isnull=True)),
        ).order_by('-entry_count').first()
        is_winner = bool(top_user and str(top_user.id) == str(request.user.id) and top_user.entry_count > 0)

    return {
        'today': _today_str(),
        'analytics': analytics,
        'stats': kpi,
        'platforms': PLATFORMS,
        'recent_entries': entries.select_related('member').order_by('-created_at')[:6],
        'today_entries': today_entries.select_related('member').order_by('-created_at')[:5],
        'notices': Notice.objects.filter(deleted_at__isnull=True).select_related('created_by').order_by('-created_at')[:5],
        'is_winner': is_winner,
    }


@login_required
def cms_dashboard(request):
    period = request.GET.get('period', 'month')
    ctx = _dashboard_context(period=period, request=request)
    ctx['user'] = request.user
    ctx['title'] = 'Content Dashboard'
    return render(request, 'cms/dashboard.html', ctx)


@login_required
def dashboard_tab(request):
    period = request.GET.get('period', 'month')
    ctx = _dashboard_context(period=period, request=request)
    return _tab_response(request, 'cms/dashboard_tab.html', ctx)


@login_required
def new_entry_tab(request):
    sponsors = Sponsor.objects.filter(deleted_at__isnull=True)
    initial = {
        'date': _today_str(),
        'time': timezone.now().strftime('%H:%M'),
    }
    return _tab_response(request, 'cms/new_entry.html', {
        'platforms': PLATFORMS,
        'sponsors': sponsors,
        'initial': initial,
        'user': request.user,
    })


@login_required
def all_entries_tab(request):
    today = _today_str()
    qs = ContentEntry.objects.filter(deleted_at__isnull=True).select_related('member', 'sponsor')
    sponsors = Sponsor.objects.filter(deleted_at__isnull=True)
    users = User.objects.filter(is_active=True)

    search = request.GET.get('search', '')
    sponsor_id = request.GET.get('sponsor', '')
    member_id = request.GET.get('member', '')
    date_from = request.GET.get('date_from', '')
    date_to = request.GET.get('date_to', '')
    if not date_from and not date_to:
        qs = qs.filter(entry_date=today)
    else:
        if date_from and date_to:
            try:
                d1 = datetime.strptime(date_from, '%Y-%m-%d').date()
                d2 = datetime.strptime(date_to, '%Y-%m-%d').date()
                if (d2 - d1).days > 90:
                    date_to = (d1 + timedelta(days=90)).strftime('%Y-%m-%d')
                    qs = qs.filter(entry_date__gte=date_from, entry_date__lte=date_to)
            except (ValueError, TypeError):
                pass

    if search:
        qs = qs.filter(
            Q(headline__icontains=search) | Q(slug__icontains=search) |
            Q(member__username__icontains=search) | Q(comment__icontains=search)
        )
    if sponsor_id:
        qs = qs.filter(sponsor_id=sponsor_id)
    if member_id:
        qs = qs.filter(member_id=member_id)
    if date_from:
        qs = qs.filter(entry_date__gte=date_from)
    if date_to:
        qs = qs.filter(entry_date__lte=date_to)

    if request.GET.get('export') == 'csv':
        rows = []
        for e in qs.order_by('-entry_date', '-entry_time'):
            links_str = ' | '.join(
                f'{p["label"]}: {e.links.get(p["key"], "")}'
                for p in PLATFORMS if e.links.get(p["key"])
            )
            rows.append([
                e.entry_date.strftime('%Y-%m-%d'),
                e.entry_time.strftime('%H:%M') if e.entry_time else '',
                e.member.username,
                e.headline,
                e.slug,
                e.sponsor.name if e.sponsor else '',
                links_str,
                e.comment or '',
            ])
        return _csv_response(
            'content-entries.csv',
            ['Date', 'Time', 'Member', 'Headline', 'Slug', 'Sponsor', 'Links', 'Comment'],
            rows,
        )

    now = timezone.now()
    stats = {
        'total': qs.count(),
        'this_month': qs.filter(entry_date__year=now.year, entry_date__month=now.month).count(),
        'sponsored': qs.filter(sponsor__isnull=False).count(),
        'sponsor_count': sponsors.count(),
    }

    page_number = request.GET.get('page', '1')
    paginator = Paginator(qs.order_by('-entry_date', '-entry_time'), 25)
    try:
        entries_page = paginator.get_page(page_number)
    except Exception:
        entries_page = paginator.get_page(1)

    months_dict = {}
    for e in entries_page.object_list:
        key = e.entry_date.strftime('%Y-%m')
        if key not in months_dict:
            months_dict[key] = []
        months_dict[key].append(e)

    months = []
    for key in sorted(months_dict.keys(), reverse=True):
        year_str, month_str = key.split('-')
        label = _bengali_month(month_str) + ' ' + year_str
        months.append({
            'key': key,
            'label': label,
            'entries': months_dict[key],
            'is_open': key == now.strftime('%Y-%m'),
        })

    return _tab_response(request, 'cms/all_entries.html', {
        'months': months,
        'stats': stats,
        'sponsors': sponsors,
        'users': users,
        'platforms': PLATFORMS,
        'search': search,
        'selected_sponsor': sponsor_id,
        'selected_member': member_id,
        'date_from': date_from,
        'date_to': date_to,
        'page_obj': entries_page,
        'user': request.user,
    })


@login_required
def sponsors_tab(request):
    sponsors = Sponsor.objects.filter(deleted_at__isnull=True).order_by('-created_at')
    return _tab_response(request, 'cms/sponsors.html', {
        'sponsors': sponsors,
        'today': _today_str(),
        'user': request.user,
    })


@login_required
def leaderboard_tab(request):
    top_users = User.objects.filter(
        is_active=True,
    ).annotate(
        entry_count=Count('content_entries', filter=Q(content_entries__deleted_at__isnull=True)),
    ).order_by('-entry_count')[:5]

    is_winner = bool(top_users and str(top_users[0].id) == str(request.user.id) and top_users[0].entry_count > 0)

    return _tab_response(request, 'cms/leaderboard.html', {
        'top_users': top_users,
        'user': request.user,
        'is_winner': is_winner,
    })


def _admin_response(request, msg=None, msg_type='success'):
    users = User.objects.filter(is_active=True).order_by('username')
    pending_users = User.objects.filter(is_active=False, pending_approval=True).order_by('date_joined')
    sessions = UserSession.objects.all().order_by('-login_at')[:50]
    return _htmx_response(request, 'cms/admin_panel.html', {
        'users': users,
        'pending_users': pending_users,
        'sessions': sessions,
    }, msg, msg_type)


@login_required
def admin_panel_tab(request):
    if not request.user.is_admin:
        return HttpResponse('Unauthorized', status=403)
    return _admin_response(request)


def _leaderboard_data():
    top_users = User.objects.filter(
        is_active=True,
    ).annotate(
        entry_count=Count('content_entries', filter=Q(content_entries__deleted_at__isnull=True)),
    ).order_by('-entry_count')[:5]
    return list(top_users)


@login_required
def leaderboard_widget(request):
    top_users = cache.get_or_set('widget_leaderboard', _leaderboard_data, 15)
    is_winner = bool(top_users and str(top_users[0].id) == str(request.user.id) and top_users[0].entry_count > 0)
    return render(request, 'cms/leaderboard_widget.html', {
        'top_users': top_users,
        'is_winner': is_winner,
    })


def _sponsor_track_data():
    today = timezone.now().date()
    active = list(Sponsor.objects.filter(
        deleted_at__isnull=True,
        start_date__lte=today,
        end_date__gte=today,
    ))
    return active


@login_required
def sponsor_track_widget(request):
    today = timezone.now().date()
    active = cache.get_or_set('widget_sponsor_track', _sponsor_track_data, 15)
    return render(request, 'cms/sponsor_track_widget.html', {
        'active_sponsors': active,
        'today': today,
    })


def _contributors_data():
    top = list(User.objects.filter(is_active=True).annotate(
        entry_count=Count('content_entries', filter=Q(content_entries__deleted_at__isnull=True)),
    ).order_by('-entry_count')[:15])
    for u in top:
        u.total_count = u.entry_count
    top = sorted(top, key=lambda u: u.total_count, reverse=True)[:5]
    return top


@login_required
def contributors_widget(request):
    top = cache.get_or_set('widget_contributors', _contributors_data, 30)
    return render(request, 'cms/contributors_widget.html', {
        'top': top,
    })


@login_required
def save_entry(request):
    if request.method == 'POST':
        links = {}
        for key in ['fb', 'yt', 'ig', 'tt', 'linkedin', 'threads', 'bsky', 'dm', 'reddit']:
            val = request.POST.get(f'links_{key}', '').strip()
            if val:
                links[key] = val
        sponsor_id = request.POST.get('sponsor_id', '')
        if sponsor_id and not Sponsor.objects.filter(id=sponsor_id, deleted_at__isnull=True).exists():
            sponsor_id = None

        entry_id = request.POST.get('entry_id', '')
        slug = request.POST.get('slug', '').strip()
        if not slug:
            return _toast_response('Content Slug is required.', reverse('cms:cms-new-entry'), type='error')
        data = {
            'entry_date': request.POST.get('entry_date'),
            'entry_time': request.POST.get('entry_time'),
            'slug': slug,
            'headline': request.POST.get('headline', ''),
            'links': links,
            'sponsor_id': sponsor_id or None,
            'comment': request.POST.get('comment', ''),
            'language': request.POST.get('language', 'bn'),
        }
        if entry_id:
            entry = get_object_or_404(ContentEntry, id=entry_id, deleted_at__isnull=True)
            for k, v in data.items():
                setattr(entry, k, v)
            entry.updated_by = request.user
            entry.save()
            return _toast_response('Entry updated successfully.', reverse('cms:cms-all-entries'))
        data['member'] = request.user
        data['created_by'] = request.user
        try:
            entry = ContentEntry.objects.create(**data)
        except Exception as e:
            return _toast_response(f'Error saving entry: {str(e)[:100]}', reverse('cms:cms-new-entry'), type='error')
        return _toast_response('Entry saved successfully.', reverse('cms:cms-all-entries'))
    return redirect('cms:cms-new-entry')


@login_required
def edit_entry(request, pk):
    entry = get_object_or_404(ContentEntry, id=pk, deleted_at__isnull=True)
    sponsors = Sponsor.objects.filter(deleted_at__isnull=True)
    links = entry.links or {}
    return render(request, 'cms/new_entry.html', {
        'platforms': PLATFORMS,
        'sponsors': sponsors,
        'entry': entry,
        'links': links,
        'user': request.user,
        'editing': True,
    })


@login_required
def duplicate_entry(request, pk):
    original = get_object_or_404(ContentEntry, id=pk, deleted_at__isnull=True)
    sponsors = Sponsor.objects.filter(deleted_at__isnull=True)
    initial = {
        'date': timezone.now().strftime('%Y-%m-%d'),
        'time': timezone.now().strftime('%H:%M'),
        'slug': original.slug,
        'headline': original.headline,
        'links': original.links or {},
        'comment': original.comment,
        'sponsor_id': str(original.sponsor_id or ''),
    }
    return render(request, 'cms/new_entry.html', {
        'platforms': PLATFORMS,
        'sponsors': sponsors,
        'initial': initial,
        'links': original.links or {},
        'user': request.user,
        'duplicating': True,
    })


@login_required
@require_POST
def delete_entry(request, pk):
    entry = get_object_or_404(ContentEntry, id=pk, deleted_at__isnull=True)
    entry.deleted_at = timezone.now()
    entry.updated_by = request.user
    entry.save()
    return _toast_response('Entry deleted successfully.', reverse('cms:cms-all-entries'))


@login_required
def save_sponsor(request):
    if request.method == 'POST':
        sponsor_id = request.POST.get('sponsor_id', '')
        data = {
            'name': request.POST.get('name'),
            'daily_quota': request.POST.get('daily_quota'),
            'total_quota': request.POST.get('total_quota'),
            'start_date': request.POST.get('start_date'),
            'end_date': request.POST.get('end_date'),
            'content_type': request.POST.get('content_type', ''),
            'has_doggy': request.POST.get('has_doggy') == 'on',
            'has_popup': request.POST.get('has_popup') == 'on',
            'has_tvc': request.POST.get('has_tvc') == 'on',
            'has_gpi': request.POST.get('has_gpi') == 'on',
        }
        if sponsor_id:
            sponsor = get_object_or_404(Sponsor, id=sponsor_id, deleted_at__isnull=True)
            for k, v in data.items():
                setattr(sponsor, k, v)
            sponsor.updated_by = request.user
            sponsor.save()
            return _toast_response('Sponsor updated successfully.', reverse('cms:cms-sponsors'))
        data['created_by'] = request.user
        try:
            Sponsor.objects.create(**data)
        except Exception as e:
            return _toast_response(f'Error saving sponsor: {str(e)[:100]}', reverse('cms:cms-sponsors'), type='error')
        return _toast_response('Sponsor saved successfully.', reverse('cms:cms-sponsors'))
    return redirect('cms:cms-sponsors')


@login_required
def edit_sponsor(request, pk):
    sponsor = get_object_or_404(Sponsor, id=pk, deleted_at__isnull=True)
    today = _today_str()
    return render(request, 'cms/sponsors.html', {
        'sponsors': Sponsor.objects.filter(deleted_at__isnull=True).order_by('name'),
        'edit_sponsor': sponsor,
        'today': today,
        'user': request.user,
    })


@login_required
@require_POST
def delete_sponsor(request, pk):
    sponsor = get_object_or_404(Sponsor, id=pk, deleted_at__isnull=True)
    sponsor.deleted_at = timezone.now()
    sponsor.updated_by = request.user
    sponsor.save()
    return _toast_response('Sponsor deleted successfully.', reverse('cms:cms-sponsors'))


@login_required
def cms_leaderboard_detail(request, user_id):
    target_user = get_object_or_404(User, id=user_id, is_active=True)
    entries = ContentEntry.objects.filter(
        member=target_user, deleted_at__isnull=True
    ).select_related('sponsor').order_by('-entry_date')[:50]
    return render(request, 'cms/leaderboard_detail.html', {
        'target_user': target_user,
        'entries': entries,
        'platforms': PLATFORMS,
    })


@login_required
def cms_admin_reset_password(request, user_id):
    if not request.user.is_admin:
        return _toast_response('Unauthorized.', '', 'error')
    if request.method == 'POST':
        new_pw = request.POST.get('password', '')
        if len(new_pw) < 4:
            return _toast_response('Password must be at least 4 characters.', '', 'error')
        target_user = get_object_or_404(User, id=user_id)
        target_user.set_password(new_pw)
        target_user.must_change_password = True
        target_user.save(update_fields=['password', 'must_change_password'])
        return _admin_response(request, 'Password reset for %s.' % target_user.username)
    return _admin_response(request)


@login_required
def cms_admin_logout_session(request, session_id):
    if not request.user.is_admin:
        return _toast_response('Unauthorized.', '', 'error')
    if request.method == 'POST':
        session = get_object_or_404(UserSession, id=session_id, is_active=True)
        session.is_active = False
        session.save()
        return _admin_response(request, 'Session logged out.')
    return _admin_response(request)


# ─── User Management (Admin) ────────────────────────────────

@login_required
def cms_admin_add_user(request):
    if not request.user.is_admin:
        return _toast_response('Unauthorized.', '', 'error')
    if request.method == 'POST':
        username = request.POST.get('username', '').strip()
        password = request.POST.get('password', '')
        full_name = request.POST.get('full_name', '').strip()
        office_id = request.POST.get('office_id', '').strip()
        designation = request.POST.get('designation', '').strip()
        email = request.POST.get('email', '').strip()
        phone = request.POST.get('phone', '').strip()
        blood_group = request.POST.get('blood_group', 'A+')
        make_admin = request.POST.get('is_admin') == 'on'

        if User.objects.filter(username=username).exists():
            return _toast_response('This username is already taken.', '', 'error')
        if User.objects.filter(office_id=office_id).exists():
            return _toast_response('This Office ID is already registered.', '', 'error')
        if len(password) < 4:
            return _toast_response('Password must be at least 4 characters.', '', 'error')

        User.objects.create_user(
            username=username, password=password,
            full_name=full_name, office_id=office_id,
            designation=designation, email=email,
            phone=phone, blood_group=blood_group,
            is_admin=make_admin,
        )
        return _admin_response(request, 'User created successfully.')
    return _admin_response(request)


@login_required
def cms_admin_toggle_admin(request, user_id):
    if not request.user.is_admin:
        return _toast_response('Unauthorized.', '', 'error')
    if request.method == 'POST':
        target = get_object_or_404(User, id=user_id, is_active=True)
        if target.is_founder:
            return _toast_response('Cannot remove admin from the founder account.', '', 'error')
        target.is_admin = not target.is_admin
        target.is_superuser = target.is_admin
        target.save()
        label = 'granted admin access.' if target.is_admin else 'removed from admin.'
        return _admin_response(request, '%s %s' % (target.username, label))
    return _admin_response(request)


@login_required
def cms_admin_delete_user(request, user_id):
    if not request.user.is_admin:
        return _toast_response('Unauthorized.', '', 'error')
    if request.method == 'POST':
        target = get_object_or_404(User, id=user_id, is_active=True)
        if target.is_founder:
            return _toast_response('Cannot delete the founder account.', '', 'error')
        if target == request.user:
            return _toast_response('You cannot delete your own account.', '', 'error')
        target.is_active = False
        target.save()
        return _admin_response(request, '%s has been deactivated.' % target.username)
    return _admin_response(request)


@login_required
def approve_registration(request, user_id):
    if not request.user.is_admin:
        return _toast_response('Unauthorized.', '', 'error')
    if request.method == 'POST':
        target = get_object_or_404(User, id=user_id, pending_approval=True)
        target.is_active = True
        target.pending_approval = False
        target.save()
        return _admin_response(request, f'{target.full_name} has been approved!')
    return _admin_response(request)


@login_required
def reject_registration(request, user_id):
    if not request.user.is_admin:
        return _toast_response('Unauthorized.', '', 'error')
    if request.method == 'POST':
        target = get_object_or_404(User, id=user_id, pending_approval=True)
        name = target.full_name
        target.delete()
        return _admin_response(request, f'{name}\'s registration has been rejected.')
    return _admin_response(request)


# ─── Password Reset (Self-Service) ─────────────────────────

@login_required
def cms_logout(request):
    if request.method == 'POST':
        from django.contrib.auth import logout as auth_logout
        auth_logout(request)
    return redirect('cms:cms-login')


def cms_password_reset_request(request):
    if request.user.is_authenticated:
        return redirect('cms:cms-dashboard')
    step = request.GET.get('step', 'request')
    if request.method == 'POST' and step == 'request':
        identifier = request.POST.get('identifier', '')
        email = request.POST.get('email', '')
        phone = request.POST.get('phone', '')
        user = User.objects.filter(
            username=identifier, email=email, phone=phone
        ).first()
        if not user:
            return render(request, 'registration/password_reset_request.html', {
                'error': 'No match found. Please verify your username, email and phone number.',
                'identifier': identifier,
                'email': email,
                'phone': phone,
            })
        import random
        from django.contrib.auth.hashers import make_password, check_password
        otp = str(random.randint(100000, 999999))
        request.session['reset_otp_hash'] = make_password(otp)
        request.session['reset_user_id'] = str(user.id)
        request.session['reset_identifier'] = identifier
        return render(request, 'registration/password_reset_request.html', {
            'step': 'verify',
            'identifier': identifier,
            'user_name': user.full_name,
        })
    if request.method == 'POST' and step == 'verify':
        entered_otp = request.POST.get('otp', '')
        stored_hash = request.session.get('reset_otp_hash')
        if not stored_hash or not check_password(entered_otp, stored_hash):
            return render(request, 'registration/password_reset_request.html', {
                'step': 'verify',
                'otp_error': 'Incorrect code. Please try again.',
                'identifier': request.session.get('reset_identifier', ''),
            })
        return render(request, 'registration/password_reset_confirm.html', {
            'valid': True,
        })
    return render(request, 'registration/password_reset_request.html', {
        'step': 'request',
    })


def cms_password_reset_confirm(request):
    if request.user.is_authenticated:
        return redirect('cms:cms-dashboard')
    user_id = request.session.get('reset_user_id')
    if not user_id:
        return redirect('cms:cms-password-reset')
    if request.method == 'POST':
        password = request.POST.get('password', '')
        password2 = request.POST.get('password2', '')
        if len(password) < 4:
            return render(request, 'registration/password_reset_confirm.html', {
                'error': 'Password must be at least 4 characters.',
            })
        if password != password2:
            return render(request, 'registration/password_reset_confirm.html', {
                'error': 'Passwords do not match.',
            })
        user = get_object_or_404(User, id=user_id)
        user.set_password(password)
        user.must_change_password = False
        user.save(update_fields=['password', 'must_change_password'])
        request.session.flush()
        return render(request, 'registration/password_reset_confirm.html', {
            'done': True,
        })
    return redirect('cms:cms-password-reset')


def _notice_response(request, msg=None, msg_type='success'):
    notices = Notice.objects.filter(deleted_at__isnull=True).select_related('created_by')
    return _htmx_response(request, 'cms/notices_section.html', {
        'notices': notices,
        'user': request.user,
    }, msg, msg_type)


@login_required
def notices_tab(request):
    return _notice_response(request)


@login_required
def create_notice(request):
    if not request.user.is_admin:
        return _notice_response(request, 'Only admins can create notices.', 'error')
    if request.method == 'POST':
        title = request.POST.get('title', '').strip()
        content = request.POST.get('content', '').strip()
        if not title or not content:
            return _notice_response(request, 'Title and content are required.', 'error')
        Notice.objects.create(
            title=title,
            content=content,
            created_by=request.user,
        )
        return _notice_response(request, 'Notice posted successfully!')
    return _notice_response(request)


@login_required
def notice_detail(request, pk):
    notice = get_object_or_404(Notice, id=pk, deleted_at__isnull=True)
    return render(request, 'cms/notice_detail_modal.html', {'notice': notice})


@login_required
@require_POST
def delete_notice(request, pk):
    if not request.user.is_admin:
        return _notice_response(request, 'Only admins can delete notices.', 'error')
    notice = get_object_or_404(Notice, id=pk, deleted_at__isnull=True)
    notice.soft_delete()
    return _notice_response(request, 'Notice deleted successfully!')


# ─── ROLE & PERMISSION MANAGEMENT ───

def _get_permission_tree():
    """Return all permissions grouped by app with human-readable names."""
    cts = ContentType.objects.prefetch_related('permission_set').order_by('app_label', 'model')
    tree = {}
    for ct in cts:
        perms = ct.permission_set.all()
        if not perms.exists():
            continue
        mc = ct.model_class()
        app_verbose = str(mc._meta.app_config.verbose_name if mc and hasattr(mc._meta, 'app_config') else ct.app_label)
        model_verbose = str(mc._meta.verbose_name if mc else ct.model)
        app_label = ct.app_label
        if app_label not in tree:
            tree[app_label] = {'verbose_name': app_verbose, 'models': {}}
        tree[app_label]['models'][ct.model] = {
            'verbose_name': model_verbose,
            'perms': list(perms),
        }
    return tree


@login_required
def roles_tab(request):
    if not request.user.is_admin:
        return HttpResponse('Unauthorized', status=403)
    groups = Group.objects.annotate(user_count=Count('user')).order_by('name')
    permission_tree = _get_permission_tree()
    return _tab_response(request, 'cms/roles_list.html', {
        'groups': groups,
        'permission_tree': permission_tree,
    })


@login_required
def save_role(request):
    if not request.user.is_admin:
        return HttpResponse('Unauthorized', status=403)
    if request.method == 'POST':
        role_id = request.POST.get('role_id', '').strip()
        name = request.POST.get('name', '').strip()
        if not name:
            return _toast_response('Role name is required.', reverse('cms:cms-roles'), 'error')
        group, created = (Group.objects.get_or_create(id=role_id, defaults={'name': name})
                          if role_id else (Group.objects.create(name=name), True))
        if not created and role_id:
            group.name = name
            group.save(update_fields=['name'])
        perm_ids = request.POST.getlist('permissions')
        group.permissions.set(Permission.objects.filter(id__in=perm_ids))
        msg = f'Role "{name}" {"created" if created else "updated"} with {len(perm_ids)} permission(s).'
        return _toast_response(msg, reverse('cms:cms-roles'))
    return redirect('cms:cms-roles')


@login_required
def edit_role(request, pk):
    if not request.user.is_admin:
        return HttpResponse('Unauthorized', status=403)
    group = get_object_or_404(Group, id=pk)
    permission_tree = _get_permission_tree()
    selected = set(group.permissions.values_list('id', flat=True))
    return render(request, 'cms/role_form.html', {
        'group': group,
        'permission_tree': permission_tree,
        'selected': selected,
    })


@login_required
@require_POST
def delete_role(request, pk):
    if not request.user.is_admin:
        return HttpResponse('Unauthorized', status=403)
    group = get_object_or_404(Group, id=pk)
    name = group.name
    group.delete()
    return _toast_response(f'Role "{name}" deleted.', reverse('cms:cms-roles'))


# ─── USER DETAIL & EDIT ───

@login_required
def user_detail_tab(request, user_id):
    if not request.user.is_admin:
        return HttpResponse('Unauthorized', status=403)
    target = get_object_or_404(User, id=user_id)
    sessions = UserSession.objects.filter(user=target).order_by('-login_at')[:10]
    return _tab_response(request, 'cms/user_detail.html', {
        'target_user': target,
        'sessions': sessions,
    })


@login_required
def user_edit_tab(request, user_id):
    if not request.user.is_admin:
        return HttpResponse('Unauthorized', status=403)
    target = get_object_or_404(User, id=user_id)
    if request.method == 'POST':
        target.full_name = request.POST.get('full_name', target.full_name)
        target.designation = request.POST.get('designation', target.designation)
        target.office_id = request.POST.get('office_id', target.office_id)
        target.email = request.POST.get('email', target.email)
        target.phone = request.POST.get('phone', target.phone)
        target.blood_group = request.POST.get('blood_group', target.blood_group)
        target.is_active = request.POST.get('is_active') == '1'
        target.save(update_fields=[
            'full_name', 'designation', 'office_id', 'email',
            'phone', 'blood_group', 'is_active',
        ])
        group_ids = request.POST.getlist('groups')
        target.groups.set(Group.objects.filter(id__in=group_ids))
        perm_ids = request.POST.getlist('user_permissions')
        target.user_permissions.set(Permission.objects.filter(id__in=perm_ids))
        return redirect('cms:cms-admin')
    groups = Group.objects.all().order_by('name')
    user_group_ids = set(target.groups.values_list('id', flat=True))
    user_perm_ids = set(target.user_permissions.values_list('id', flat=True))
    permission_tree = _get_permission_tree()
    return _tab_response(request, 'cms/user_edit.html', {
        'target_user': target,
        'groups': groups,
        'user_group_ids': user_group_ids,
        'permission_tree': permission_tree,
        'selected': user_perm_ids,
    })


# ─── ARCHIVE SYSTEM ───

MODULE_MAP = [
    ('entries', 'Content Entries', 'bi-file-earmark-text-fill'),
]

MONTH_NAMES = ['', 'January', 'February', 'March', 'April', 'May', 'June',
               'July', 'August', 'September', 'October', 'November', 'December']


@login_required
def deleted_data_tab(request):
    module = request.GET.get('module', 'entries')
    section = request.GET.get('section', 'all')
    days = int(request.GET.get('days', '30'))

    since = timezone.now() - timedelta(days=days)

    items = []
    count = 0

    if module == 'entries':
        qs = ContentEntry.objects.filter(
            deleted_at__isnull=False,
            deleted_at__gte=since,
        ).select_related('member', 'sponsor', 'updated_by').order_by('-deleted_at')
        count = qs.count()
        items = qs[:100]

    totals = {
        'entries': ContentEntry.objects.filter(deleted_at__isnull=False).count(),
    }

    module_map = [
        ('entries', 'Uploads', 'bi bi-file-earmark-text-fill'),
    ]

    days_options = [7, 14, 30, 90]

    return _tab_response(request, 'cms/deleted_data.html', {
        'module': module,
        'module_map': module_map,
        'items': items,
        'count': count,
        'totals': totals,
        'days': days,
        'days_options': days_options,
        'since': since.date(),
    })


@login_required
@require_POST
def restore_deleted_item(request):
    model_name = request.POST.get('model', '')
    item_id = request.POST.get('id', '')
    if not model_name or not item_id:
        return _toast_response('Missing parameters.', '', 'error')
    model_map = {
        'entry': ContentEntry,
    }
    model_class = model_map.get(model_name)
    if not model_class:
        return _toast_response('Invalid model.', '', 'error')
    try:
        item = model_class.objects.get(id=item_id, deleted_at__isnull=False)
        item.deleted_at = None
        item.updated_by = request.user
        item.save()
        return _toast_response('Item restored successfully.', reverse('cms:cms-deleted-data'))
    except model_class.DoesNotExist:
        return _toast_response('Item not found.', '', 'error')


@login_required
def content_deletion_tab(request):
    records = ContentDeletion.objects.select_related(
        'content_entry', 'content_entry__member', 'recorded_by'
    ).order_by('-created_at')[:100]
    entries = ContentEntry.objects.filter(deleted_at__isnull=True).select_related(
        'member', 'sponsor'
    ).order_by('-entry_date', '-entry_time')[:200]
    platform_list = [
        {'key': 'fb', 'label': 'Facebook'},
        {'key': 'yt', 'label': 'YouTube'},
        {'key': 'ig', 'label': 'Instagram'},
        {'key': 'tt', 'label': 'TikTok'},
        {'key': 'linkedin', 'label': 'LinkedIn'},
        {'key': 'threads', 'label': 'Threads'},
        {'key': 'bsky', 'label': 'Bluesky'},
        {'key': 'dm', 'label': 'Dailymotion'},
        {'key': 'reddit', 'label': 'Reddit'},
    ]
    return _tab_response(request, 'cms/content_deletion.html', {
        'records': records,
        'entries': entries,
        'platform_list': platform_list,
        'user': request.user,
    })


@login_required
def save_content_deletion(request):
    if request.method == 'POST':
        entry_id = request.POST.get('entry_id', '')
        if not entry_id:
            return _toast_response('Please select a content entry.', '', 'error')
        platforms = ','.join(request.POST.getlist('platforms'))
        if not platforms:
            return _toast_response('Please select at least one platform.', '', 'error')
        deleted_at_str = request.POST.get('deleted_at', '')
        from datetime import datetime
        try:
            deleted_at = datetime.strptime(deleted_at_str, '%Y-%m-%d %H:%M') if deleted_at_str else timezone.now()
        except (ValueError, TypeError):
            deleted_at = timezone.now()
        ContentDeletion.objects.create(
            content_entry_id=entry_id,
            platforms=platforms,
            deleted_at=deleted_at,
            instructed_by=request.POST.get('instructed_by', ''),
            reason=request.POST.get('reason', ''),
            notes=request.POST.get('notes', ''),
            recorded_by=request.user,
        )
        return _toast_response('Deletion record saved.', reverse('cms:cms-content-deletion'))
    return redirect('cms:cms-content-deletion')


@login_required
@require_POST
def delete_content_deletion(request, pk):
    record = get_object_or_404(ContentDeletion, id=pk)
    record.delete()
    return _toast_response('Deletion record removed.', reverse('cms:cms-content-deletion'))


@login_required
def archive_tab(request):
    now = timezone.now()
    year = int(request.GET.get('year', now.year))
    month = int(request.GET.get('month', now.month))
    module = request.GET.get('module', 'entries')
    search_q = request.GET.get('search', '').strip()

    start_date = date(year, month, 1)
    if month == 12:
        end_date = date(year + 1, 1, 1)
    else:
        end_date = date(year, month + 1, 1)

    items = []
    count = 0
    deleted_ids = set()
    management_deleted_ids = set()

    if module == 'entries':
        qs = ContentEntry.objects.filter(
            entry_date__gte=start_date,
            entry_date__lt=end_date,
        ).select_related('member', 'sponsor').order_by('-entry_date', '-entry_time')
        if search_q:
            qs = qs.filter(Q(headline__icontains=search_q) | Q(slug__icontains=search_q) | Q(member__username__icontains=search_q))
        count = qs.count()
        items = qs[:200]
        # Check which entries have management-requested deletion records
        from apps.content.models import ContentDeletion
        del_ids = ContentDeletion.objects.filter(
            content_entry_id__in=[i.id for i in items]
        ).values_list('content_entry_id', flat=True)
        management_deleted_ids = set(str(i) for i in del_ids)
        for i in items:
            if i.deleted_at:
                deleted_ids.add(str(i.id))

    prev_month = month - 1 if month > 1 else 12
    prev_year = year if month > 1 else year - 1
    next_month = month + 1 if month < 12 else 1
    next_year = year if month < 12 else year + 1

    return _tab_response(request, 'cms/archive.html', {
        'module': module,
        'year': year,
        'month': month,
        'month_name': MONTH_NAMES[month],
        'prev_month': prev_month,
        'prev_year': prev_year,
        'next_month': next_month,
        'next_year': next_year,
        'module_map': MODULE_MAP,
        'items': items,
        'count': count,
        'search': search_q,
        'today': now.date(),
        'user': request.user,
        'deleted_ids': deleted_ids,
        'management_deleted_ids': management_deleted_ids,
    })


@login_required
def archive_view_item(request, module, pk):
    deletion_info = None
    if module == 'entries':
        item = get_object_or_404(ContentEntry.objects.select_related('member', 'sponsor'), id=pk)
        del_rec = ContentDeletion.objects.filter(content_entry=item).order_by('-created_at').first()
        if del_rec:
            deletion_info = {
                'instructed_by': del_rec.instructed_by,
                'reason': del_rec.reason,
                'platforms': del_rec.platforms,
                'deleted_at': del_rec.deleted_at,
                'notes': del_rec.notes,
                'recorded_by': del_rec.recorded_by,
            }
    else:
        return HttpResponse('Invalid module', status=400)

    return render(request, 'cms/archive_item_detail.html', {
        'module': module,
        'item': item,
        'deletion_info': deletion_info,
    })


# ─── REPORT GENERATOR ───

REPORT_MODULE_CHOICES = ReportConfig.MODULE_CHOICES
REPORT_AGG_CHOICES = ReportConfig.AGGREGATION_CHOICES
REPORT_PERIOD_CHOICES = ReportConfig.PERIOD_CHOICES
REPORT_CHART_CHOICES = ReportConfig.CHART_CHOICES


@login_required
def reports_tab(request):
    configs = ReportConfig.objects.filter(created_by=request.user, is_deleted=False)
    return _tab_response(request, 'reports/reports_list.html', {
        'configs': configs,
    })


@login_required
def report_builder(request, pk=None):
    config = None
    if pk:
        config = get_object_or_404(ReportConfig, pk=pk, created_by=request.user, is_deleted=False)
    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        description = request.POST.get('description', '').strip()
        module = request.POST.get('module', 'entries')
        aggregation = request.POST.get('aggregation', 'list')
        period = request.POST.get('period', 'this_month')
        date_from = request.POST.get('date_from', '') or None
        date_to = request.POST.get('date_to', '') or None
        show_chart = request.POST.get('show_chart', 'none')
        filters = {}
        for key in request.POST:
            if key.startswith('filter_'):
                val = request.POST.get(key)
                if val:
                    filters[key.replace('filter_', '', 1)] = val
        if name:
            if config:
                config.name = name
                config.description = description
                config.module = module
                config.aggregation = aggregation
                config.period = period
                config.date_from = date_from
                config.date_to = date_to
                config.show_chart = show_chart
                config.filters = filters
                config.save()
            else:
                config = ReportConfig.objects.create(
                    name=name, description=description, module=module,
                    aggregation=aggregation, period=period,
                    date_from=date_from, date_to=date_to,
                    show_chart=show_chart, filters=filters,
                    created_by=request.user,
                )
            return redirect('cms:cms-reports')
    return render(request, 'reports/report_builder.html', {
        'config': config,
        'modules': REPORT_MODULE_CHOICES,
        'aggregations': REPORT_AGG_CHOICES,
        'periods': REPORT_PERIOD_CHOICES,
        'charts': REPORT_CHART_CHOICES,
    })


@login_required
@require_POST
def report_delete(request, pk):
    config = get_object_or_404(ReportConfig, pk=pk, created_by=request.user)
    config.is_deleted = True
    config.save()
    return redirect('cms:cms-reports')


@login_required
def report_run(request, pk):
    config = get_object_or_404(ReportConfig, pk=pk, created_by=request.user, is_deleted=False)
    engine = ReportEngine(config)
    engine.execute()
    return render(request, 'reports/report_output.html', {
        'config': config,
        'engine': engine,
    })


@login_required
def report_export_csv(request, pk):
    config = get_object_or_404(ReportConfig, pk=pk, created_by=request.user, is_deleted=False)
    engine = ReportEngine(config)
    engine.execute()
    csv_data = engine.to_csv()
    response = HttpResponse(csv_data, content_type='text/csv; charset=utf-8-sig')
    safe_name = config.name.replace(' ', '_').replace('/', '_')[:50]
    response['Content-Disposition'] = f'attachment; filename="{safe_name}.csv"'
    return response


@login_required
def report_export_pdf(request, pk):
    config = get_object_or_404(ReportConfig, pk=pk, created_by=request.user, is_deleted=False)
    engine = ReportEngine(config)
    engine.execute()
    html = render_to_string('reports/report_pdf.html', {
        'config': config,
        'engine': engine,
    })
    safe_name = config.name.replace(' ', '_').replace('/', '_')[:50]
    return render_to_pdf_response(html, f'{safe_name}.pdf')


@login_required
def content_calendar_tab(request, year=None, month=None):
    now = timezone.now()
    y = year or now.year
    m = month or now.month
    try:
        month_date = date(int(y), int(m), 1)
    except (ValueError, TypeError):
        month_date = now.date().replace(day=1)
    import calendar as cal_mod
    _, last_day = cal_mod.monthrange(month_date.year, month_date.month)
    month_start = month_date
    month_end = month_date.replace(day=last_day)
    entries_by_day = defaultdict(list)
    qs = ContentEntry.objects.filter(
        deleted_at__isnull=True,
        entry_date__gte=month_start,
        entry_date__lte=month_end,
    ).select_related('member', 'sponsor').order_by('entry_date', 'entry_time')
    for e in qs:
        entries_by_day[e.entry_date.day].append(e)
    weeks = []
    week = [None] * month_date.weekday()
    for day in range(1, last_day + 1):
        d = month_date.replace(day=day)
        week.append({'day': day, 'date': d, 'entries': entries_by_day.get(day, [])})
        if len(week) == 7:
            weeks.append(week)
            week = []
    if week:
        while len(week) < 7:
            week.append(None)
        weeks.append(week)
    prev_month = month_date - timedelta(days=1)
    next_month = month_date + timedelta(days=last_day)
    month_label = month_date.strftime('%B %Y')
    user = request.user
    return _tab_response(request, 'cms/calendar.html', {
        'weeks': weeks,
        'month_label': month_label,
        'month_year': month_date.strftime('%Y-%m'),
        'prev_year': prev_month.year,
        'prev_month': prev_month.month,
        'next_year': next_month.year,
        'next_month': next_month.month,
        'user': user,
    })


# ─── Duty Roster ─────────────────────────────────────────────────

@login_required
def roster_tab(request):
    today = timezone.now().date()
    view_mode = request.GET.get('view', 'week')

    if view_mode == 'month':
        month_param = request.GET.get('month')
        year_param = request.GET.get('year')
        if month_param and isinstance(month_param, str) and '-' in month_param:
            try:
                parts = month_param.split('-')
                year = int(parts[0])
                month = int(parts[1])
            except (ValueError, TypeError, IndexError):
                year = today.year
                month = today.month
        else:
            try:
                year = int(year_param) if year_param else today.year
                month = int(month_param) if month_param else today.month
            except (ValueError, TypeError):
                year = today.year
                month = today.month
        import calendar as cal_mod
        _, last_day = cal_mod.monthrange(year, month)
        month_start = date(year, month, 1)
        month_end = date(year, month, last_day)
        rosters = DutyRoster.objects.filter(
            date__gte=month_start, date__lte=month_end,
        ).select_related('employee', 'shift').order_by('date', 'employee')
        roster_by_day = defaultdict(list)
        for r in rosters:
            roster_by_day[r.date.day].append(r)
        weeks = []
        week = [None] * month_start.weekday()
        for day in range(1, last_day + 1):
            d = month_start.replace(day=day)
            week.append({'day': day, 'date': d, 'rosters': roster_by_day.get(day, [])})
            if len(week) == 7:
                weeks.append(week)
                week = []
        if week:
            while len(week) < 7:
                week.append(None)
            weeks.append(week)
        prev = month_start - timedelta(days=1)
        next_d = month_end + timedelta(days=1)
        shifts = list(Shift.objects.filter(is_active=True).order_by('start_time'))
        palette = ['#2563eb', '#059669', '#d97706', '#dc2626', '#7c3aed', '#0891b2', '#db2777']
        shift_colors = {s.id: palette[i % len(palette)] for i, s in enumerate(shifts)}

        
        return _tab_response(request, 'cms/roster.html', {
            'view_mode': 'month',
            'weeks': weeks,
            'today': today,
            'month_label': month_start.strftime('%B %Y'),
            'month_year': month_start.strftime('%Y-%m'),
            'prev_year': prev.year,
            'prev_month': prev.month,
            'next_year': next_d.year,
            'next_month': next_d.month,
            'shifts': shifts,
            'employees': User.objects.filter(is_active=True).order_by('full_name'),
            'shift_colors': shift_colors,
        })

    if view_mode == 'day':
        day_param = request.GET.get('day')
        if day_param:
            try:
                day_date = datetime.strptime(day_param, '%Y-%m-%d').date()
            except ValueError:
                day_date = today
        else:
            day_date = today

        day_rosters = DutyRoster.objects.filter(
            date=day_date,
        ).select_related('employee', 'shift').order_by('shift__start_time', 'employee__full_name')

        shifts = Shift.objects.filter(is_active=True).order_by('start_time')
        employees = User.objects.filter(is_active=True).order_by('full_name')

        rosters_by_shift = defaultdict(list)
        for r in day_rosters:
            rosters_by_shift[r.shift_id].append(r)

        prev_day = day_date - timedelta(days=1)
        next_day = day_date + timedelta(days=1)
        return _tab_response(request, 'cms/roster.html', {
            'view_mode': 'day',
            'day_date': day_date,
            'day_label': day_date.strftime('%A, %b %d, %Y'),
            'day_param': day_date.isoformat(),
            'prev_day': prev_day.isoformat(),
            'next_day': next_day.isoformat(),
            'is_today': day_date == today,
            'shifts': shifts,
            'employees': employees,
            'rosters_by_shift': dict(rosters_by_shift),
            'today': today,
        })

    # ── Week view (default) ──
    week_start_param = request.GET.get('week_start')
    if week_start_param:
        try:
            week_start = datetime.strptime(week_start_param, '%Y-%m-%d').date()
        except ValueError:
            week_start = today
    else:
        week_start = today
    week_start = week_start - timedelta(days=week_start.weekday())
    week_end = week_start + timedelta(days=6)

    days = []
    for i in range(7):
        d = week_start + timedelta(days=i)
        days.append({'date': d, 'label': d.strftime('%a'), 'day': d.day, 'is_today': d == today})

    week_rosters = DutyRoster.objects.filter(
        date__gte=week_start, date__lte=week_end,
    ).select_related('employee', 'shift').order_by('shift__start_time', 'employee__full_name')

    shifts = Shift.objects.filter(is_active=True).order_by('start_time')
    employees = User.objects.filter(is_active=True).order_by('full_name')

    roster_grid = {}
    for r in week_rosters:
        key = r.date.isoformat()
        if key not in roster_grid:
            roster_grid[key] = defaultdict(list)
        roster_grid[key][r.shift_id].append(r)

    prev_week = week_start - timedelta(days=7)
    next_week = week_start + timedelta(days=7)
    week_label = week_start.strftime('%b %d') + ' — ' + week_end.strftime('%b %d, %Y')
    return _tab_response(request, 'cms/roster.html', {
        'view_mode': 'week',
        'days': days,
        'shifts': shifts,
        'employees': employees,
        'roster_grid': dict(roster_grid),
        'week_start': week_start.isoformat(),
        'prev_week': prev_week.isoformat(),
        'next_week': next_week.isoformat(),
        'week_label': week_label,
        'today': today,
    })


@login_required
@require_POST
def roster_save(request):
    if not request.user.is_admin:
        return _toast_response('Not Allowed', '', 'error')
    month_param = request.POST.get('month')
    if not month_param or '-' not in month_param:
        return _toast_response('Invalid month.', '', 'error')
    try:
        year = int(month_param.split('-')[0])
        month = int(month_param.split('-')[1])
    except (ValueError, IndexError):
        return _toast_response('Invalid month format.', '', 'error')
    import calendar as cal_mod
    _, last_day = cal_mod.monthrange(year, month)
    shift_ids = request.POST.getlist('shift_ids')
    employee_ids = request.POST.getlist('employee_ids')
    note = request.POST.get('note', '')
    if not shift_ids or not employee_ids:
        return _toast_response('Select at least one shift and one employee.', '', 'error')
    total_created = 0
    for day in range(1, last_day + 1):
        d = date(year, month, day)
        for sid in shift_ids:
            shift = Shift.objects.filter(id=sid, is_active=True).first()
            if not shift:
                continue
            for eid in employee_ids:
                DutyRoster.objects.get_or_create(
                    employee_id=eid, date=d, shift=shift,
                    defaults={'note': note, 'assigned_by': request.user},
                )
                total_created += 1
    return _toast_response(
        f'Saved {total_created} roster entries for {month_param}.',
        reverse('cms:cms-roster') + f'?view=month&year={year}&month={month}',
    )


@login_required
@require_POST
def roster_apply_flexible_all(request):
    """Fill the selected month's roster with the flexible shift for every active CMS user.

    Existing planned shifts are intentionally kept; flexible assignments fill only
    employee-days that do not already have a roster entry.
    """
    if not request.user.is_admin:
        return _toast_response('Not Allowed', '', 'error')
    month_param = request.POST.get('month', '').strip()
    try:
        year, month = map(int, month_param.split('-', 1))
        if not 1 <= month <= 12 or not 2000 <= year <= 2099:
            raise ValueError
    except (ValueError, TypeError):
        return _toast_response('Choose a valid roster month.', reverse('cms:cms-roster'), 'error')
    shift = Shift.objects.filter(is_active=True, is_flexible_24h=True).order_by('created_at').first()
    if not shift:
        return _toast_response('Create and activate a flexible 24-hour shift first.', reverse('cms:cms-shift-manage'), 'error')
    _, last_day = calendar.monthrange(year, month)
    today = timezone.localdate()
    if date(year, month, last_day) < today:
        return _toast_response('A flexible roster can only be applied to today or a future date.', reverse('cms:cms-roster'), 'error')
    first_day = max(1, today.day) if (year, month) == (today.year, today.month) else 1
    employees = list(User.objects.filter(is_active=True))
    existing_days = set(DutyRoster.objects.filter(
        employee__in=employees, date__range=(date(year, month, first_day), date(year, month, last_day))
    ).values_list('employee_id', 'date'))
    to_create = []
    preserved = 0
    for day in range(first_day, last_day + 1):
        roster_date = date(year, month, day)
        for employee in employees:
            if (employee.id, roster_date) in existing_days:
                preserved += 1
                continue
            to_create.append(DutyRoster(
                employee=employee, date=roster_date, shift=shift,
                note='Flexible roster — all-day newsroom coverage', assigned_by=request.user,
            ))
    DutyRoster.objects.bulk_create(to_create, ignore_conflicts=True, batch_size=1000)
    return _toast_response(
        f'Flexible roster applied to {len(to_create)} employee-days. {preserved} existing assignments were preserved.',
        reverse('cms:cms-roster') + f'?view=month&year={year}&month={month}',
    )


@login_required
def roster_day_edit(request):
    if not request.user.is_admin:
        return _toast_response('Not Allowed', '', 'error')
    day_param = request.GET.get('date')
    if not day_param:
        return _toast_response('No date provided.', '', 'error')
    try:
        day_date = datetime.strptime(day_param, '%Y-%m-%d').date()
    except ValueError:
        return _toast_response('Invalid date.', '', 'error')

    shifts = Shift.objects.filter(is_active=True).order_by('start_time')
    employees = User.objects.filter(is_active=True).order_by('full_name')

    day_rosters = DutyRoster.objects.filter(date=day_date).select_related('employee', 'shift')
    from collections import defaultdict
    roster_by_shift = defaultdict(list)
    for r in day_rosters:
        roster_by_shift[str(r.shift_id)].append(str(r.employee_id))

    return render(request, 'cms/roster_day_editor.html', {
        'day_date': day_date,
        'day_label': day_date.strftime('%A, %b %d, %Y'),
        'shifts': shifts,
        'employees': employees,
        'roster_by_shift': dict(roster_by_shift),
    })


@login_required
@require_POST
def roster_day_save(request):
    if not request.user.is_admin:
        return _toast_response('Not Allowed', '', 'error')
    date_param = request.POST.get('date')
    note = request.POST.get('note', '')
    if not date_param:
        return _toast_response('No date provided.', '', 'error')
    try:
        day_date = datetime.strptime(date_param, '%Y-%m-%d').date()
    except ValueError:
        return _toast_response('Invalid date.', '', 'error')

    shifts = Shift.objects.filter(is_active=True)
    total_created = 0
    for shift in shifts:
        emp_ids = request.POST.getlist(f'shift_{shift.id}')
        if emp_ids:
            DutyRoster.objects.filter(date=day_date, shift=shift).delete()
            for emp_id in emp_ids:
                DutyRoster.objects.create(
                    employee_id=emp_id,
                    date=day_date,
                    shift=shift,
                    note=note,
                    assigned_by=request.user,
                )
                total_created += 1

    return _toast_response(
        f'Saved {total_created} roster entries for {day_date}.',
        reverse('cms:cms-roster') + f'?view=month&year={day_date.year}&month={day_date.month}',
    )


@login_required
@require_POST
def roster_delete(request, pk):
    if not request.user.is_admin:
        return _toast_response('Not Allowed', '', 'error')
    try:
        roster = DutyRoster.objects.get(id=pk)
        roster.delete()
        return _toast_response('Roster entry deleted.', reverse('cms:cms-roster'))
    except DutyRoster.DoesNotExist:
        return _toast_response('Not found.', '', 'error')


# ─── Weekly Roster Builder ────────────────────────────────────────

@login_required
def roster_weekly_builder(request):
    if not request.user.is_admin:
        return _toast_response('Not Allowed', '', 'error')

    today = timezone.now().date()

    # Determine week start
    week_start_param = request.GET.get('week_start')
    if week_start_param:
        try:
            week_start = datetime.strptime(week_start_param, '%Y-%m-%d').date()
        except ValueError:
            week_start = today
    else:
        week_start = today
    # Always start from Monday
    week_start = week_start - timedelta(days=week_start.weekday())
    week_end = week_start + timedelta(days=6)

    shifts = Shift.objects.filter(is_active=True).order_by('start_time')
    employees = User.objects.filter(is_active=True).order_by('full_name')

    # Build the 7-day list
    days = []
    for i in range(7):
        d = week_start + timedelta(days=i)
        days.append({
            'date': d,
            'date_str': d.isoformat(),
            'label': d.strftime('%a'),
            'day_num': d.day,
            'month_label': d.strftime('%b'),
            'is_today': d == today,
            'is_past': d < today,
        })

    # Load existing rosters for this week
    week_rosters = DutyRoster.objects.filter(
        date__gte=week_start, date__lte=week_end,
    ).select_related('employee', 'shift').order_by('shift__start_time', 'employee__full_name')

    # Build nested dict: {shift_id: {date_str: [employee_ids]}}
    # Also keep employee objects for display
    roster_grid = {}           # shift_uuid_str -> date_str -> [emp_uuid_str]
    roster_names = {}          # shift_uuid_str -> date_str -> [emp_name]
    for r in week_rosters:
        sid = str(r.shift_id)
        dkey = r.date.isoformat()
        roster_grid.setdefault(sid, {}).setdefault(dkey, []).append(str(r.employee_id))
        roster_names.setdefault(sid, {}).setdefault(dkey, []).append(r.employee.full_name)

    prev_week = week_start - timedelta(days=7)
    next_week = week_start + timedelta(days=7)
    week_label = f"{week_start.strftime('%d %b')} — {week_end.strftime('%d %b, %Y')}"

    return _tab_response(request, 'cms/roster_weekly_builder.html', {
        'days': days,
        'shifts': shifts,
        'employees': employees,
        'roster_grid_json': json.dumps(roster_grid),
        'roster_names_json': json.dumps(roster_names),
        'week_start': week_start.isoformat(),
        'prev_week': prev_week.isoformat(),
        'next_week': next_week.isoformat(),
        'week_label': week_label,
        'today': today,
    })


@login_required
@require_POST
def roster_weekly_builder_save(request):
    if not request.user.is_admin:
        return _toast_response('Not Allowed', '', 'error')

    week_start_param = request.POST.get('week_start')
    if not week_start_param:
        return _toast_response('No week provided.', '', 'error')
    try:
        week_start = datetime.strptime(week_start_param, '%Y-%m-%d').date()
    except ValueError:
        return _toast_response('Invalid week date.', '', 'error')

    week_start = week_start - timedelta(days=week_start.weekday())
    week_end = week_start + timedelta(days=6)
    note = request.POST.get('note', '')

    shifts = Shift.objects.filter(is_active=True)
    days = [week_start + timedelta(days=i) for i in range(7)]

    total_created = 0
    total_deleted = 0

    for shift in shifts:
        for day in days:
            field_name = f'cell_{shift.id}_{day.isoformat()}'
            emp_ids = request.POST.getlist(field_name)

            # Get existing entries for this (shift, day)
            existing_qs = DutyRoster.objects.filter(date=day, shift=shift)
            existing_emp_ids = set(str(r.employee_id) for r in existing_qs)
            new_emp_ids = set(str(e) for e in emp_ids)

            # Delete entries no longer selected
            to_delete = existing_emp_ids - new_emp_ids
            if to_delete:
                deleted_count, _ = DutyRoster.objects.filter(
                    date=day, shift=shift, employee_id__in=to_delete
                ).delete()
                total_deleted += deleted_count

            # Create new entries
            for emp_id in (new_emp_ids - existing_emp_ids):
                _, created = DutyRoster.objects.get_or_create(
                    employee_id=emp_id, date=day, shift=shift,
                    defaults={'note': note, 'assigned_by': request.user},
                )
                if created:
                    total_created += 1

    return _toast_response(
        f'Roster saved! {total_created} added, {total_deleted} removed.',
        reverse('cms:cms-roster-weekly-builder') + f'?week_start={week_start.isoformat()}',
    )


@login_required
def my_roster_tab(request):
    today = timezone.now().date()
    rosters = DutyRoster.objects.filter(
        employee=request.user,
        date__gte=today - timedelta(days=7),
        date__lte=today + timedelta(days=30),
    ).select_related('shift').order_by('date')
    return _tab_response(request, 'cms/my_roster.html', {
        'rosters': rosters,
        'today': today,
        'user': request.user,
    })


# ─── Shift Management ────────────────────────────────────────────

@login_required
def shift_manage_tab(request):
    if not request.user.is_admin:
        return _toast_response('Not Allowed', '', 'error')
    shifts = Shift.objects.all().order_by('start_time')
    return _tab_response(request, 'cms/shift_manage.html', {
        'shifts': shifts,
        'user': request.user,
    })


@login_required
@require_POST
def shift_save(request):
    if not request.user.is_admin:
        return _toast_response('Not Allowed', '', 'error')
    shift_id = request.POST.get('shift_id', '').strip()
    name = request.POST.get('name', '').strip()
    code = request.POST.get('code', '').strip().upper()
    start_time = request.POST.get('start_time', '').strip()
    end_time = request.POST.get('end_time', '').strip()
    flexible_24h = request.POST.get('is_flexible_24h') == 'on'
    duty_hours = request.POST.get('duty_hours', '8').strip()
    break_minutes = request.POST.get('break_duration_minutes', '0').strip()
    grace_minutes = request.POST.get('late_grace_minutes', '0').strip()
    is_active = request.POST.get('is_active') == 'on'
    if not name or not code or (not flexible_24h and not all([start_time, end_time])):
        return _toast_response('Name and code are required; fixed shifts also need start and end times.', '', 'error')
    try:
        st = datetime.strptime(start_time, '%H:%M').time() if start_time else time.min
        et = datetime.strptime(end_time, '%H:%M').time() if end_time else time.min
        if flexible_24h:
            st = et = time.min
        duty_hours = Decimal(duty_hours)
        break_minutes = int(break_minutes or 0)
        grace_minutes = int(grace_minutes or 0)
        if duty_hours <= 0 or duty_hours > 10 or duty_hours * 2 != (duty_hours * 2).to_integral_value() or not 0 <= break_minutes <= 720 or not 0 <= grace_minutes <= 240:
            return _toast_response('Scheduled duty target must be 0.5–10 hours; break 0–720 minutes; grace 0–240 minutes. Flexible 24-hour is the attendance window, not a 24-hour work target.', '', 'error')
    except (ValueError, InvalidOperation):
        return _toast_response('Invalid time format. Use HH:MM.', '', 'error')
    if shift_id:
        try:
            shift = Shift.objects.get(id=shift_id)
            if Shift.objects.exclude(id=shift.id).filter(code=code).exists():
                return _toast_response(f'Shift code "{code}" already exists.', '', 'error')
            shift.name = name
            shift.code = code
            shift.start_time = st
            shift.end_time = et
            shift.duty_hours = duty_hours
            shift.break_duration_minutes = break_minutes
            shift.late_grace_minutes = grace_minutes
            shift.is_flexible_24h = flexible_24h
            shift.is_active = is_active
            shift.save()
            return _toast_response(f'Shift "{name}" updated.', reverse('cms:cms-roster'))
        except (Shift.DoesNotExist, ValidationError):
            return _toast_response('Shift not found.', '', 'error')
    else:
        if Shift.objects.filter(code=code).exists():
            return _toast_response(f'Shift code "{code}" already exists.', '', 'error')
        Shift.objects.create(
            name=name, code=code, start_time=st, end_time=et, duty_hours=duty_hours,
            break_duration_minutes=break_minutes, late_grace_minutes=grace_minutes, is_active=is_active,
            is_flexible_24h=flexible_24h,
        )
        return _toast_response(f'Shift "{name}" created.', reverse('cms:cms-roster'))


@login_required
@require_POST
def shift_toggle(request, pk):
    if not request.user.is_admin:
        return _toast_response('Not Allowed', '', 'error')
    try:
        shift = Shift.objects.get(id=pk)
        shift.is_active = not shift.is_active
        shift.save(update_fields=['is_active'])
        status = 'activated' if shift.is_active else 'deactivated'
        return _toast_response(f'Shift "{shift.name}" {status}.', reverse('cms:cms-roster'))
    except (Shift.DoesNotExist, ValidationError):
        return _toast_response('Shift not found.', '', 'error')


@login_required
@require_POST
def shift_delete(request, pk):
    if not request.user.is_admin:
        return _toast_response('Not Allowed', '', 'error')
    try:
        shift = Shift.objects.get(id=pk)
        if shift.rosters.exists() or shift.attendance_records.exists() or shift.change_requests_to.exists():
            return _toast_response('This shift is used by attendance, rosters, or change requests. Deactivate it instead.', '', 'error')
        name = shift.name
        shift.delete()
        return _toast_response(f'Shift "{name}" deleted.', reverse('cms:cms-roster'))
    except Shift.DoesNotExist:
        return _toast_response('Shift not found.', '', 'error')


def _parse_clock(value):
    value = (value or '').strip()
    return datetime.strptime(value, '%H:%M').time() if value else None


def _parse_hhmm_minutes(value, allow_blank=True):
    value = (value or '').strip()
    if not value and allow_blank:
        return None
    pieces = value.split(':')
    if len(pieces) != 2:
        raise ValueError('Enter a duration as HH:MM.')
    hours, minutes = int(pieces[0]), int(pieces[1])
    if hours < 0 or not 0 <= minutes < 60 or hours * 60 + minutes > 720:
        raise ValueError('Duration must be between 00:00 and 12:00.')
    return hours * 60 + minutes


def _source_duration_minutes(value):
    value = (value or '').strip()
    if not value:
        return 0
    try:
        hours, minutes = value.split(':', 1)
        hours, minutes = int(hours), int(minutes)
        if hours < 0 or not 0 <= minutes < 60:
            return 0
        return min(65535, hours * 60 + minutes)
    except (ValueError, TypeError):
        return 0


def _attendance_filters(request):
    from_text = request.GET.get('from', '').strip()
    to_text = request.GET.get('to', '').strip()
    try:
        from_date = date.fromisoformat(from_text) if from_text else timezone.localdate()
    except ValueError:
        from_date = timezone.localdate()
    try:
        to_date = date.fromisoformat(to_text) if to_text else from_date
    except ValueError:
        to_date = from_date
    if to_date < from_date:
        from_date, to_date = to_date, from_date
    employee_filter = request.GET.get('employee', '').strip()
    if employee_filter:
        try:
            if not AttendanceEmployee.objects.filter(id=employee_filter).exists():
                employee_filter = ''
        except (ValueError, ValidationError):
            employee_filter = ''
    department_filter = request.GET.get('department', '').strip()
    return from_date, to_date, employee_filter, department_filter


def _apply_approved_leave_targets(records, from_date, to_date):
    approved = LeaveRequest.objects.filter(status=LeaveRequest.Status.APPROVED,
        start_date__lte=to_date, end_date__gte=from_date).only('employee_id','start_date','end_date','duration_type','hours')
    rules = {}
    full_leave = set()
    for leave in approved:
        day = max(leave.start_date, from_date)
        last = min(leave.end_date, to_date)
        while day <= last:
            rules[(leave.employee_id, day)] = (leave.duration_type, leave.hours)
            if leave.duration_type == 'full':
                full_leave.add((leave.employee_id, day))
            day += timedelta(days=1)
    for row in records:
        rule = rules.get((row.employee.user_id, row.date)) if row.employee.user_id else None
        target = row.duty_duration_minutes
        if rule:
            duration_type, hours = rule
            if duration_type == 'full':
                target = row.duty_duration_minutes if (row.clock_in or row.clock_out or row.total_minutes) else 0
            elif duration_type == 'half':
                target //= 2
            elif duration_type == 'hourly' and hours:
                target = max(0, target - int(Decimal(hours) * 60))
        if row.source == Attendance.Source.COMP_OFF or row.compensatory_holiday_id:
            target = 0
        row.__dict__['_effective_duty_minutes'] = target
    return full_leave


def _attendance_report_rows(employees, from_date, to_date, department=''):
    """Classify days over whole weeks so filters do not change which absence is a day off."""
    employees = list(employees)
    if not employees:
        return []
    start = from_date - timedelta(days=from_date.weekday())
    today = timezone.localdate()
    last_complete_day = today - timedelta(days=1)
    rows = list(Attendance.objects.filter(
        employee__in=employees, date__range=(start, to_date),
    ).select_related('employee', 'shift'))
    by_day = {(row.employee_id, row.date): row for row in rows}
    identities = defaultdict(list)
    for employee in employees:
        if employee.user_id:
            identities[employee.user_id].append(employee)

    for roster in DutyRoster.objects.filter(
        employee_id__in=identities, date__range=(start, min(to_date, last_complete_day)),
    ).select_related('shift').order_by('id'):
        for employee in identities[roster.employee_id]:
            key = employee.id, roster.date
            if key not in by_day:
                by_day[key] = Attendance(
                    employee=employee, date=roster.date, department=employee.department,
                    shift=roster.shift, timetable=roster.shift.name,
                    duty_duration_minutes=int(roster.shift.duty_hours * 60),
                )
                by_day[key].report_only = True

    full_leave = _apply_approved_leave_targets(by_day.values(), start, to_date)
    roster_days_off = {
        (entry.employee_id, entry.week_start): entry.off_date
        for entry in RosterDayOff.objects.filter(employee__in=employees, week_start__range=(start, to_date))
    }
    configured_days = {(employee_id, off_date) for (employee_id, _), off_date in roster_days_off.items()}
    for employee in employees:
        weekday = employee.weekly_day_off
        if weekday is None or from_date > today:
            continue
        day = from_date + timedelta(days=(weekday - from_date.weekday()) % 7)
        while day <= min(to_date, today):
            week = day - timedelta(days=day.weekday())
            if (employee.id, week) not in roster_days_off:
                configured_days.add((employee.id, day))
            day += timedelta(days=7)
    employee_by_id = {employee.id: employee for employee in employees}
    for employee_id, day in configured_days:
        employee = employee_by_id[employee_id]
        key = employee_id, day
        if from_date <= day <= min(to_date, today) and key not in by_day and (employee.user_id, day) not in full_leave:
            row = Attendance(employee=employee, date=day, department=employee.department, work_day=0)
            row.report_only = True
            by_day[key] = row

    used_weeks = set(roster_days_off)
    for row in sorted(by_day.values(), key=lambda row: row.date):
        worked = bool(row.clock_in or row.clock_out or row.total_minutes)
        planned_off = (row.employee_id, row.date) in configured_days
        if row.leave_request_id or row.compensatory_holiday_id:
            continue
        if row.source in (Attendance.Source.LEAVE, Attendance.Source.COMP_OFF) or (row.employee.user_id, row.date) in full_leave:
            if (row.employee.user_id, row.date) in full_leave:
                row._report_status = 'Approved leave'
            continue
        if planned_off and worked:
            row._report_status = 'Worked on Day Off'
        if worked or row.date > today or (row.date == today and not planned_off):
            continue
        week = row.employee_id, row.date - timedelta(days=row.date.weekday())
        no_fixed_day = row.employee.weekly_day_off is None
        if planned_off or (no_fixed_day and row.duty_duration_minutes and week not in used_weeks):
            row._report_status = 'Day Off'
            row._effective_duty_minutes = 0
            row.work_day = 0
            used_weeks.add(week)
        elif row.duty_duration_minutes:
            row._report_status = 'Absent'
    return sorted(
        (row for row in by_day.values() if from_date <= row.date <= to_date
         and (not department or department.casefold() in row.department.casefold())),
        key=lambda row: (-row.date.toordinal(), row.employee.name.casefold(), row.employee.employee_code),
    )


def _report_employees(employee_filter):
    employees = AttendanceEmployee.objects.all()
    return employees.filter(pk=employee_filter) if employee_filter else employees


@login_required
@require_POST
def attendance_weekly_day_off_save(request):
    if not request.user.is_admin:
        return HttpResponse('Not allowed.', status=403)
    employee_id = request.POST.get('employee', '')
    weekday = request.POST.get('weekday', '')
    if weekday not in ('', *(str(value) for value in AttendanceEmployee.Weekday.values)):
        return HttpResponse('Select a valid weekly day off.', status=400)
    try:
        employee = get_object_or_404(AttendanceEmployee, pk=employee_id)
    except ValidationError:
        return HttpResponse('Select an employee.', status=400)
    employee.weekly_day_off = int(weekday) if weekday else None
    employee.save(update_fields=['weekly_day_off', 'updated_at'])
    return redirect('cms:cms-attendance')


@login_required
@require_POST
def attendance_roster_day_off_save(request):
    if not request.user.is_admin:
        return HttpResponse('Not allowed.', status=403)
    try:
        off_date = date.fromisoformat(request.POST.get('off_date', ''))
        employee = get_object_or_404(AttendanceEmployee, pk=request.POST.get('employee', ''))
        if not 1900 <= off_date.year < 9999:
            raise ValueError
    except (ValueError, ValidationError):
        return HttpResponse('Select an employee and a valid day off date.', status=400)
    week_start = off_date - timedelta(days=off_date.weekday())
    if request.POST.get('action') == 'remove':
        RosterDayOff.objects.filter(employee=employee, week_start=week_start, off_date=off_date).delete()
    else:
        RosterDayOff.objects.update_or_create(employee=employee, week_start=week_start, defaults={'off_date': off_date})
    query = urlencode({'from': week_start.isoformat(), 'to': (week_start + timedelta(days=6)).isoformat()})
    return redirect(f"{reverse('cms:cms-attendance')}?{query}")


@login_required
def attendance_tab(request):
    if not request.user.is_admin:
        return _toast_response('Not Allowed', '', 'error')
    from_date, to_date, employee_filter, department_filter = _attendance_filters(request)
    computed = _attendance_report_rows(_report_employees(employee_filter), from_date, to_date, department_filter)
    page = Paginator(computed, 50).get_page(request.GET.get('page'))
    late_count = sum(1 for row in computed if row.late_minutes > 0)
    overtime_minutes = sum(row.overtime_minutes for row in computed)
    short_count = sum(1 for row in computed if row.short_minutes > 0)
    absent_count = sum(row.report_status == 'Absent' for row in computed)
    departments = Attendance.objects.exclude(department='').values_list('department', flat=True).distinct().order_by('department')
    roster_week = from_date - timedelta(days=from_date.weekday())
    return _tab_response(request, 'cms/attendance.html', {
        'records': page, 'employees': AttendanceEmployee.objects.all(),
        'shifts': Shift.objects.filter(is_active=True).order_by('start_time'),
        'departments': departments, 'from_date': from_date, 'to_date': to_date,
        'employee_filter': employee_filter, 'department_filter': department_filter,
        'total_records': len(computed), 'late_count': late_count,
        'overtime_display': Attendance.format_minutes(overtime_minutes),
        'worked_total_display': Attendance.format_minutes(sum(row.total_minutes for row in computed)),
        'short_duty_display': Attendance.format_minutes(sum(row.short_minutes for row in computed)),
        'short_count': short_count, 'absent_count': absent_count,
        'day_off_count': sum(row.report_status in ('Day Off', 'Worked on Day Off') for row in computed),
        'weekly_day_off_choices': AttendanceEmployee.Weekday.choices,
        'roster_week': roster_week,
        'roster_days_off': RosterDayOff.objects.filter(week_start=roster_week).select_related('employee'),
        'today': timezone.localdate(), 'user': request.user,
    })


@login_required
@require_POST
def attendance_save(request):
    if not request.user.is_admin:
        return _toast_response('Not Allowed', '', 'error')
    try:
        employee = AttendanceEmployee.objects.filter(id=request.POST.get('employee_id')).first()
    except ValidationError:
        employee = None
    if not employee:
        return _toast_response('Select an active employee.', '', 'error')
    try:
        attendance_date = date.fromisoformat(request.POST.get('date', ''))
        work_day = Decimal(request.POST.get('work_day', '1'))
        if work_day not in (Decimal('0'), Decimal('0.5'), Decimal('1')):
            raise ValueError('Work day must be 0, 0.5, or 1.')
        shift = Shift.objects.filter(id=request.POST.get('shift_id'), is_active=True).first() if request.POST.get('shift_id') else None
        if request.POST.get('shift_id') and not shift:
            raise ValueError('Select an active timetable.')
        scheduled_in = shift.start_time if shift else _parse_clock(request.POST.get('scheduled_check_in'))
        scheduled_out = shift.end_time if shift else _parse_clock(request.POST.get('scheduled_check_out'))
        clock_in = _parse_clock(request.POST.get('clock_in'))
        clock_out = _parse_clock(request.POST.get('clock_out'))
        if bool(clock_in) != bool(clock_out):
            raise ValueError('Enter both first Clock In and last Clock Out, or leave both blank.')
        break_minutes = _parse_hhmm_minutes(request.POST.get('break_duration'), allow_blank=True)
        if break_minutes is None and shift:
            break_minutes = shift.break_duration_minutes
        source = request.POST.get('source', Attendance.Source.ZKTECO)
        if source not in (Attendance.Source.ZKTECO, Attendance.Source.MANUAL):
            source = Attendance.Source.ZKTECO
    except (ValueError, InvalidOperation, TypeError, ValidationError):
        return _toast_response('Check the date, times, work day, and duration fields.', '', 'error')
    values = {
        'employee': employee, 'date': attendance_date,
        'department': request.POST.get('department', '').strip()[:120],
        'timetable': shift.name if shift else request.POST.get('timetable', '').strip()[:120],
        'shift': shift, 'scheduled_check_in': scheduled_in, 'scheduled_check_out': scheduled_out,
        'duty_duration_minutes': int(Decimal(shift.duty_hours) * 60) if shift else 0,
        'late_grace_minutes': shift.late_grace_minutes if shift else 0,
        'break_duration_minutes': break_minutes, 'work_day': work_day,
        'clock_in': clock_in, 'clock_out': clock_out, 'source': source,
        'clock_out_next_day': request.POST.get('clock_out_next_day') == 'on',
        'note': request.POST.get('note', '').strip()[:300], 'created_by': request.user,
    }
    record_id = request.POST.get('attendance_id', '').strip()
    try:
        if record_id:
            record = get_object_or_404(Attendance, id=record_id)
            if not clock_in and not clock_out:
                values['total_minutes'] = _source_duration_minutes(
                    (record.source_data or {}).get('Worked Hours') or (record.source_data or {}).get('Total Hours'),
                )
            for key, value in values.items():
                setattr(record, key, value)
            record.save()
            message = 'Attendance record updated.'
        else:
            record = Attendance.objects.create(**values)
            message = 'Attendance record saved.'
    except IntegrityError:
        return _toast_response('This employee already has an attendance record for that date. Edit the existing row instead.', '', 'error')
    except ValidationError:
        return _toast_response('Invalid attendance record.', '', 'error')
    return _toast_response(message, reverse('cms:cms-attendance') + f'?from={attendance_date}&to={attendance_date}')


@login_required
@require_POST
def attendance_delete(request, pk):
    if not request.user.is_admin:
        return _toast_response('Not Allowed', '', 'error')
    record = get_object_or_404(Attendance, id=pk)
    day = record.date
    record.delete()
    return _toast_response('Attendance record deleted.', reverse('cms:cms-attendance') + f'?from={day}&to={day}')


@login_required
def attendance_export(request):
    if not request.user.is_admin:
        return _toast_response('Not Allowed', '', 'error')
    from_date, to_date, employee_filter, department_filter = _attendance_filters(request)
    rows = _attendance_report_rows(_report_employees(employee_filter), from_date, to_date, department_filter)
    source_headers = list(dict.fromkeys(key for row in rows for key in (row.source_data or {}).keys()))
    headers = ['Employee ID','First Name','Department','Date','Weekday','Timetable','Check In','Check Out','Duty Duration','Break Duration','Work Day','Clock In','Clock Out','Out Next Day','Total Hrs','Difference','Overtime','Late Minutes','Short Duty','Source','Note','Status'] + source_headers
    export_rows = [[r.employee.employee_code, r.employee.name, r.department, r.date, r.weekday, r.timetable,
          r.scheduled_check_in or '', r.scheduled_check_out or '', r.effective_duty_display, r.break_duration_display,
          r.work_day, r.clock_in or '', r.clock_out or '', 'Yes' if r.clock_out_next_day else 'No', r.total_hours_display, r.variance_display,
          Attendance.format_minutes(r.overtime_minutes), r.late_minutes, Attendance.format_minutes(r.short_minutes), '' if getattr(r, 'report_only', False) else r.get_source_display(), r.note, r.report_status,
          *[(r.source_data or {}).get(key, '') for key in source_headers]] for r in rows]
    totals = [''] * len(headers)
    totals[0] = 'REPORT TOTALS'
    totals[14] = Attendance.format_minutes(sum(r.total_minutes for r in rows))
    totals[18] = Attendance.format_minutes(sum(r.short_minutes for r in rows))
    export_rows.append(totals)
    return _csv_response(f'attendance-{from_date}-to-{to_date}.csv', headers, export_rows)


@login_required
def attendance_export_pdf(request):
    if not request.user.is_admin:
        return _toast_response('Not Allowed', '', 'error')
    from_date, to_date, employee_filter, department_filter = _attendance_filters(request)
    rows = _attendance_report_rows(_report_employees(employee_filter), from_date, to_date, department_filter)
    employee = AttendanceEmployee.objects.filter(pk=employee_filter).first() if employee_filter else None
    return _attendance_pdf_response(rows, from_date, to_date, employee=employee,
                                   department=department_filter, generated_by=request.user,
                                   filename='channel-one-attendance-report.pdf')


def build_monthly_attendance_zip(archive, start_date, generated_by):
    month = start_date.isoformat()[:7]
    end_date = start_date.replace(day=calendar.monthrange(start_date.year, start_date.month)[1])

    employees = list(AttendanceEmployee.objects.order_by('employee_code'))
    rows = _attendance_report_rows(employees, start_date, end_date)
    rows_by_employee = defaultdict(list)
    for row in reversed(rows):
        rows_by_employee[row.employee_id].append(row)

    filenames = set()
    with ZipFile(archive, mode='w', compression=ZIP_DEFLATED, compresslevel=1) as bundle:
        for employee in employees:
            code = slugify(employee.employee_code, allow_unicode=True) or 'id'
            stem = f'employee-{code}-attendance-{month}'
            filename = f'{stem}.pdf'
            suffix = 2
            while filename.casefold() in filenames:
                filename = f'{stem}-{suffix}.pdf'
                suffix += 1
            filenames.add(filename.casefold())
            report = _attendance_pdf_response(
                rows_by_employee[employee.id], start_date, end_date,
                employee=employee, employee_label=f'{employee.employee_code} · {employee.name}',
                generated_by=generated_by, filename='attendance.pdf',
            )
            bundle.writestr(filename, report.content)


def _personal_attendance_range(request):
    today = timezone.localdate()
    start_text = request.GET.get('from', '').strip()
    end_text = request.GET.get('to', '').strip()
    try:
        start_date = date.fromisoformat(start_text) if start_text else today.replace(day=1)
    except ValueError:
        start_date = today.replace(day=1)
    try:
        end_date = date.fromisoformat(end_text) if end_text else today
    except ValueError:
        end_date = today
    if end_date < start_date:
        start_date, end_date = end_date, start_date
    return start_date, end_date


@login_required
def my_attendance_tab(request):
    employee = AttendanceEmployee.objects.filter(user=request.user).first()
    start_date, end_date = _personal_attendance_range(request)
    rows = _attendance_report_rows([employee] if employee else [], start_date, end_date)
    page = Paginator(rows, 50).get_page(request.GET.get('page'))
    return _tab_response(request, 'cms/my_attendance.html', {
        'employee': employee, 'records': page, 'from_date': start_date, 'to_date': end_date,
        'total_records': len(rows), 'worked_display': Attendance.format_minutes(sum(row.total_minutes for row in rows)),
        'overtime_display': Attendance.format_minutes(sum(row.overtime_minutes for row in rows)),
        'short_duty_display': Attendance.format_minutes(sum(row.short_minutes for row in rows)),
        'short_count': sum(1 for row in rows if row.short_minutes),
        'absent_count': sum(row.report_status == 'Absent' for row in rows),
        'day_off_count': sum(row.report_status in ('Day Off', 'Worked on Day Off') for row in rows),
        'user': request.user,
    })


@login_required
def my_attendance_export(request):
    employee = AttendanceEmployee.objects.filter(user=request.user).first()
    start_date, end_date = _personal_attendance_range(request)
    records = _attendance_report_rows([employee] if employee else [], start_date, end_date)
    source_headers = list(dict.fromkeys(key for row in records for key in (row.source_data or {}).keys()))
    headers = ['Employee ID','Name','Department','Date','Weekday','Shift','Clock In','Clock Out','Out Next Day','Duty Target','Worked Hours','Overtime','Late Minutes','Short Duty','Status'] + source_headers
    export_rows = [
        [row.employee.employee_code, row.employee.name, row.department, row.date, row.weekday,
         row.timetable, row.clock_in or '', row.clock_out or '', 'Yes' if row.clock_out_next_day else 'No',
         row.effective_duty_display, row.total_hours_display, row.overtime_display,
         row.late_minutes, row.short_display, row.report_status, *[(row.source_data or {}).get(key, '') for key in source_headers]]
        for row in records
    ]
    totals = [''] * len(headers)
    totals[0] = 'REPORT TOTALS'
    totals[10] = Attendance.format_minutes(sum(row.total_minutes for row in records))
    totals[13] = Attendance.format_minutes(sum(row.short_minutes for row in records))
    export_rows.append(totals)
    return _csv_response(f'my-attendance-{start_date}-to-{end_date}.csv', headers, export_rows)


def _attendance_pdf_response(rows, start_date, end_date, *, employee=None, employee_label='', department='', generated_by, filename):
    return attendance_pdf_response(
        rows, start_date, end_date,
        employee_label=employee_label or (employee.name if employee else 'All employees'),
        department=department or (employee.department if employee else ''),
        generated_by=(f'{generated_by.full_name} ({generated_by.username})'
                      if generated_by.full_name else generated_by.username),
        filename=filename,
    )


@login_required
def my_attendance_export_pdf(request):
    employee = AttendanceEmployee.objects.filter(user=request.user).first()
    start_date, end_date = _personal_attendance_range(request)
    rows = _attendance_report_rows([employee] if employee else [], start_date, end_date)
    return _attendance_pdf_response(rows, start_date, end_date, employee=employee,
                                   employee_label=employee.name if employee else request.user.full_name,
                                   generated_by=request.user,
                                   filename='my-channel-one-attendance-report.pdf')


@login_required
def salary_tab(request):
    if request.user.is_admin:
        profiles = SalaryProfile.objects.select_related('employee', 'employee__user').order_by('employee__name')
        statements = PayrollStatement.objects.select_related('employee', 'employee__user', 'prepared_by')[:250]
        employees = AttendanceEmployee.objects.filter(user__isnull=False, user__is_active=True).select_related('user').order_by('name')
        return _tab_response(request, 'cms/salary.html', {
            'user': request.user, 'profiles': profiles, 'statements': statements,
            'employees': employees, 'year': timezone.localdate().year,
            'month': timezone.localdate().month,
            'unlinked_employee_count': AttendanceEmployee.objects.filter(user__isnull=True).count(),
        })
    employee = AttendanceEmployee.objects.filter(user=request.user).select_related('user').first()
    profile = SalaryProfile.objects.filter(employee=employee, is_active=True).first() if employee else None
    statements = PayrollStatement.objects.filter(employee=employee).order_by('-year', '-month')[:36] if employee else []
    return _tab_response(request, 'cms/salary.html', {
        'user': request.user, 'employee': employee, 'profile': profile,
        'statements': statements, 'employees': [], 'year': timezone.localdate().year,
        'month': timezone.localdate().month,
    })


@login_required
@require_POST
def salary_create_employee_accounts(request):
    if not request.user.is_admin:
        return _toast_response('Not Allowed', '', 'error')
    employees = list(AttendanceEmployee.objects.filter(user__isnull=True).order_by('employee_code'))
    code_to_employee = {employee.employee_code.strip(): employee for employee in employees if employee.employee_code.strip()}
    codes = list(code_to_employee)
    existing_usernames = set(User.objects.filter(username__in=codes).values_list('username', flat=True))
    existing_office_ids = set(User.objects.filter(office_id__in=codes).values_list('office_id', flat=True))
    conflicts = existing_usernames | existing_office_ids
    eligible_codes = [code for code in codes if code not in conflicts]
    skipped = len(employees) - len(eligible_codes)
    created_accounts = []
    if eligible_codes:
        # All accounts intentionally use the same short-lived starter password;
        # force rotation at first login. Hash once so provisioning hundreds of
        # clock records does not exceed the web request timeout.
        from django.contrib.auth.hashers import make_password
        starter_hash = make_password('abc123')
        by_code = code_to_employee
        for code in eligible_codes:
            employee = by_code[code]
            account = User(
                username=code,
                full_name=employee.name.strip() or code,
                office_id=code,
                designation='Employee',
                email='', phone='', blood_group='A+',
                is_admin=False, is_superuser=False, is_staff=False,
                is_active=True, pending_approval=False,
                must_change_password=True, password=starter_hash,
            )
            created_accounts.append(account)
        with transaction.atomic():
            User.objects.bulk_create(created_accounts, ignore_conflicts=True, batch_size=500)
            inserted_by_code = dict(User.objects.filter(
                id__in=[account.id for account in created_accounts],
            ).values_list('username', 'id'))
            employees_to_link = []
            for code, account_id in inserted_by_code.items():
                employee = by_code.get(code)
                if employee:
                    employee.user_id = account_id
                    employees_to_link.append(employee)
            if employees_to_link:
                AttendanceEmployee.objects.bulk_update(employees_to_link, ['user'], batch_size=500)
    created = len(inserted_by_code) if eligible_codes else 0
    return _toast_response(
        f'Created {created} employee login(s); skipped {skipped} employee ID conflict(s) for HR review. '
        'New employee accounts must change the starter password at first login.',
        reverse('cms:cms-salary'),
    )


@login_required
@require_POST
def salary_profile_save(request):
    if not request.user.is_admin:
        return _toast_response('Not Allowed', '', 'error')
    employee = AttendanceEmployee.objects.filter(id=request.POST.get('employee_id'), user__isnull=False).first()
    if not employee:
        return _toast_response('Choose an employee linked to a CMS account.', reverse('cms:cms-salary'), 'error')
    try:
        amounts = {}
        for field in ('basic_salary', 'dearness_allowance', 'ad_hoc_interim', 'other_monthly_allowances', 'minimum_wage_reference'):
            value = Decimal(request.POST.get(field, '0') or '0').quantize(Decimal('0.01'))
            if value < 0 or value > Decimal('9999999999.99'):
                raise InvalidOperation
            amounts[field] = value
    except (InvalidOperation, ValueError, TypeError):
        return _toast_response('Enter valid non-negative salary amounts.', reverse('cms:cms-salary'), 'error')
    profile, _ = SalaryProfile.objects.get_or_create(employee=employee)
    for field, value in amounts.items():
        setattr(profile, field, value)
    profile.wage_category = request.POST.get('wage_category', '').strip()[:160]
    profile.is_active = request.POST.get('is_active') == 'on'
    profile.updated_by = request.user
    profile.save()
    return _toast_response(f'Salary profile saved for {employee.name}.', reverse('cms:cms-salary'))


@login_required
@require_POST
def payroll_statement_save(request):
    if not request.user.is_admin:
        return _toast_response('Not Allowed', '', 'error')
    employee = AttendanceEmployee.objects.filter(id=request.POST.get('employee_id'), user__isnull=False).first()
    if not employee:
        return _toast_response('Choose an employee linked to a CMS account.', reverse('cms:cms-salary'), 'error')
    try:
        year = int(request.POST.get('year', ''))
        month = int(request.POST.get('month', ''))
        if year < 2000 or year > 2099 or month < 1 or month > 12:
            raise ValueError
        values = {}
        for field in ('bonus', 'other_additions', 'deductions'):
            amount = Decimal(request.POST.get(field, '0') or '0').quantize(Decimal('0.01'))
            if amount < 0 or amount > Decimal('9999999999.99'):
                raise InvalidOperation
            values[field] = amount
    except (ValueError, InvalidOperation, TypeError):
        return _toast_response('Enter a valid pay period and non-negative amounts.', reverse('cms:cms-salary'), 'error')
    profile = SalaryProfile.objects.filter(employee=employee, is_active=True).first()
    if not profile:
        return _toast_response('Save an active salary profile for this employee first.', reverse('cms:cms-salary'), 'error')
    statement, created = PayrollStatement.objects.get_or_create(employee=employee, year=year, month=month)
    if not created and statement.is_final:
        return _toast_response('This payroll statement is finalized and locked.', reverse('cms:cms-salary'), 'error')
    start_date = date(year, month, 1)
    end_date = date(year, month, calendar.monthrange(year, month)[1])
    rows = list(Attendance.objects.filter(employee=employee, date__range=(start_date, end_date)).select_related('shift'))
    _apply_approved_leave_targets(rows, start_date, end_date)
    statement.basic_salary = profile.basic_salary
    statement.dearness_allowance = profile.dearness_allowance
    statement.ad_hoc_interim = profile.ad_hoc_interim
    statement.other_monthly_allowances = profile.other_monthly_allowances
    statement.overtime_minutes = sum(row.overtime_minutes for row in rows)
    statement.bonus = values['bonus']
    statement.other_additions = values['other_additions']
    statement.deductions = values['deductions']
    statement.wage_category = profile.wage_category
    statement.minimum_wage_reference = profile.minimum_wage_reference
    statement.note = request.POST.get('note', '').strip()[:500]
    statement.is_final = request.POST.get('is_final') == 'on'
    statement.prepared_by = request.user
    statement.save()
    return _toast_response(f'{"Created" if created else "Updated"} payroll for {employee.name}, {year}-{month:02d}.', reverse('cms:cms-salary'))


@login_required
def shift_change_tab(request):
    user_requests = ShiftChangeRequest.objects.select_related('employee','current_shift','requested_shift','reviewed_by')
    if not request.user.is_admin:
        user_requests = user_requests.filter(employee=request.user)
    return _tab_response(request, 'cms/shift_change.html', {
        'requests': user_requests.order_by('-created_at')[:200],
        'shifts': Shift.objects.filter(is_active=True).order_by('start_time'),
        'today': timezone.localdate(), 'user': request.user,
    })


@login_required
@require_POST
def shift_change_save(request):
    try:
        requested_date = date.fromisoformat(request.POST.get('date', ''))
        shift = Shift.objects.get(id=request.POST.get('requested_shift'), is_active=True)
    except (ValueError, ValidationError, Shift.DoesNotExist):
        return _toast_response('Choose a valid date and requested shift.', '', 'error')
    if requested_date < timezone.localdate():
        return _toast_response('A shift change request cannot be for a past date.', '', 'error')
    if ShiftChangeRequest.objects.filter(employee=request.user, date=requested_date, status=ShiftChangeRequest.Status.PENDING).exists():
        return _toast_response('A shift change request for this date is already pending.', '', 'error')
    current = DutyRoster.objects.filter(employee=request.user, date=requested_date).select_related('shift').first()
    if current and current.shift_id == shift.id:
        return _toast_response('The requested timetable is already assigned for that date.', '', 'error')
    reason = request.POST.get('reason', '').strip()
    if not reason:
        return _toast_response('Enter a reason for the requested shift change.', '', 'error')
    item = ShiftChangeRequest.objects.create(employee=request.user, date=requested_date,
        current_shift=current.shift if current else None, requested_shift=shift, reason=reason)
    try:
        from apps.notifications.models import Notification
        for admin in User.objects.filter(is_active=True, is_admin=True):
            Notification.objects.create(recipient=admin, notification_type='Notice', title='Shift change request',
                message=f'{request.user.full_name} requested {shift.name} on {requested_date}: {reason}', link='/cms/shift-change/')
    except Exception:
        logger.exception('Could not notify admins of shift change request %s', item.pk)
    return _toast_response('Shift change request submitted for approval.', reverse('cms:cms-shift-change'))


@login_required
@require_POST
def shift_change_action(request, pk):
    item = get_object_or_404(ShiftChangeRequest.objects.select_related('employee','requested_shift'), id=pk)
    action = request.POST.get('action')
    if action == 'cancel' and item.employee_id == request.user.id and item.status == ShiftChangeRequest.Status.PENDING:
        item.status = ShiftChangeRequest.Status.CANCELLED
    elif action in ('approve', 'reject') and request.user.is_admin and item.status == ShiftChangeRequest.Status.PENDING:
        with transaction.atomic():
            item.reviewed_by = request.user
            item.reviewed_at = timezone.now()
            item.review_note = request.POST.get('review_note', '').strip()[:500]
            if action == 'approve':
                DutyRoster.objects.filter(employee=item.employee, date=item.date).delete()
                DutyRoster.objects.create(employee=item.employee, date=item.date, shift=item.requested_shift,
                    assigned_by=request.user, note=f'Shift change approved: {item.review_note}'[:500])
                item.status = ShiftChangeRequest.Status.APPROVED
            else:
                item.status = ShiftChangeRequest.Status.REJECTED
            item.save(update_fields=['status','reviewed_by','reviewed_at','review_note','updated_at'])
    else:
        return _toast_response('You are not allowed to process this request.', '', 'error')
    if action == 'cancel':
        item.save(update_fields=['status','updated_at'])
    try:
        from apps.notifications.models import Notification
        if action in ('approve','reject'):
            Notification.objects.create(recipient=item.employee, notification_type='Notice', title=f'Shift request {item.get_status_display().lower()}',
                message=f'{item.date} · {item.requested_shift.name}. {item.review_note}', link='/cms/shift-change/')
    except Exception:
        logger.exception('Could not notify employee about shift change %s', item.pk)
    return _toast_response('Shift request updated.', reverse('cms:cms-shift-change'))


# ─── Leave Management ────────────────────────────────────────────

@login_required
def leave_tab(request):
    status_filter = request.GET.get('status', '')
    leaves = LeaveRequest.objects.filter(employee=request.user).select_related('leave_type', 'approved_by', 'recommender', 'recommended_by').order_by('-created_at')
    if status_filter:
        leaves = leaves.filter(status=status_filter)
    
    current_year = timezone.now().year
    leave_types = LeaveType.objects.filter(is_active=True)
    for lt in leave_types:
        _get_leave_balance(request.user, lt, current_year)
    balances = LeaveBalance.objects.filter(employee=request.user, year=current_year).select_related('leave_type')
    submitted_rows = LeaveRequest.objects.filter(employee=request.user, start_date__year=current_year, status__in=[LeaveRequest.Status.PENDING, LeaveRequest.Status.RECOMMENDED]).values('leave_type_id').annotate(total=Sum('total_days'))
    submitted_by_type = {row['leave_type_id']: row['total'] for row in submitted_rows}
    for balance in balances:
        balance.submitted_days = submitted_by_type.get(balance.leave_type_id) or Decimal('0')
        balance.available_days = balance.remaining_days - balance.submitted_days
    recommenders = User.objects.filter(is_active=True).exclude(id=request.user.id).order_by('full_name')
    refresh_compensatory_usage(request.user)
    comp_requests = CompensatoryHoliday.objects.filter(employee=request.user).select_related('reviewed_by').order_by('-created_at')
    comp_earned = CompensatoryHoliday.objects.filter(employee=request.user, status__in=[CompensatoryHoliday.Status.APPROVED, CompensatoryHoliday.Status.USED]).count()
    comp_used = CompensatoryHoliday.objects.filter(employee=request.user, status=CompensatoryHoliday.Status.USED).count()
    identity = AttendanceEmployee.objects.filter(user=request.user).first()
    eligible_offdays = []
    if identity:
        candidates = list(Attendance.objects.filter(employee=identity, date__lt=timezone.localdate(), total_minutes__gt=0).exclude(clock_in__isnull=True).exclude(clock_out__isnull=True).order_by('-date')[:120])
        candidate_dates = [row.date for row in candidates]
        rostered_dates = set(DutyRoster.objects.filter(employee=request.user, date__in=candidate_dates).values_list('date', flat=True))
        claimed_dates = set(CompensatoryHoliday.objects.filter(employee=request.user, worked_on_date__in=candidate_dates).values_list('worked_on_date', flat=True))
        eligible_offdays = [row for row in candidates if row.date not in rostered_dates and row.date not in claimed_dates]
    return _tab_response(request, 'cms/leave.html', {
        'leaves': leaves,
        'leave_types': leave_types,
        'balances': balances,
        'recommenders': recommenders,
        'status_filter': status_filter,
        'can_manage_leave': request.user.is_admin or LeaveRequest.objects.filter(recommender=request.user, status=LeaveRequest.Status.PENDING).exists(),
        'comp_requests': comp_requests,
        'comp_earned': comp_earned,
        'comp_used': comp_used,
        'comp_available': max(0, comp_earned - comp_used),
        'eligible_offdays': eligible_offdays,
        'today': timezone.localdate(),
        'user': request.user,
    })


@login_required
@require_POST
def leave_save(request):
    leave_type_id = request.POST.get('leave_type')
    start_date = request.POST.get('start_date')
    end_date = request.POST.get('end_date')
    reason = request.POST.get('reason', '').strip()
    recommender_id = request.POST.get('recommender', '').strip()
    duration_type = request.POST.get('duration_type', 'full')
    if not all([leave_type_id, start_date, end_date, reason, recommender_id]):
        return _toast_response('Leave type, dates, purpose and recommending officer are required.', '', 'error')
    try:
        leave_type = LeaveType.objects.get(id=leave_type_id, is_active=True)
        sd = datetime.strptime(start_date, '%Y-%m-%d').date()
        ed = datetime.strptime(end_date, '%Y-%m-%d').date()
        if ed < sd:
            return _toast_response('The end date cannot be earlier than the start date.', '', 'error')
        if sd.year != ed.year:
            return _toast_response('A single leave request must stay within one leave year. Please submit separate requests for each year.', '', 'error')
        if duration_type not in ('full', 'half', 'hourly') or (duration_type != 'full' and sd != ed):
            return _toast_response('Half-day and hourly applications must be for one date.', '', 'error')
        hours = Decimal(request.POST.get('hours') or '0') if duration_type == 'hourly' else None
        if duration_type == 'hourly' and (hours is None or hours <= 0 or hours > 8):
            return _toast_response('Enter hourly leave between 0.5 and 8 hours.', '', 'error')
        if duration_type == 'hourly' and hours % Decimal('0.5'):
            return _toast_response('Hourly leave must use half-hour increments.', '', 'error')
        recommender = User.objects.get(id=recommender_id, is_active=True)
    except (LeaveType.DoesNotExist, User.DoesNotExist, ValueError, InvalidOperation):
        return _toast_response('Incorrect Data.', '', 'error')
    certificate = request.FILES.get('medical_certificate')
    if leave_type.requires_medical_certificate and not certificate:
        return _toast_response('Attach the required medical certificate for this leave type.', '', 'error')
    if certificate and certificate.size > 8 * 1024 * 1024:
        return _toast_response('Medical certificate must be 8 MB or smaller.', '', 'error')
    overlap = LeaveRequest.objects.filter(employee=request.user, status__in=[LeaveRequest.Status.PENDING, LeaveRequest.Status.RECOMMENDED, LeaveRequest.Status.APPROVED], start_date__lte=ed, end_date__gte=sd).exists()
    if overlap:
        return _toast_response('You already have a pending or approved leave for these dates.', '', 'error')
    total = Decimal('0.5') if duration_type == 'half' else (hours / Decimal('8') if duration_type == 'hourly' else Decimal((ed - sd).days + 1))
    balance = _get_leave_balance(request.user, leave_type, sd.year)
    submitted = LeaveRequest.objects.filter(employee=request.user, leave_type=leave_type, start_date__year=sd.year, status__in=[LeaveRequest.Status.PENDING, LeaveRequest.Status.RECOMMENDED]).aggregate(total=Sum('total_days'))['total'] or 0
    if total + Decimal(str(submitted)) > balance.remaining_days:
        return _toast_response(f'Not enough leave balance. Available: {balance.remaining_days} day(s), already submitted: {submitted}.', '', 'error')
    try:
        leave = LeaveRequest.objects.create(
            employee=request.user,
            leave_type=leave_type,
            start_date=sd,
            end_date=ed,
            reason=reason,
            duration_type=duration_type,
            payment_status=request.POST.get('payment_status', 'with_pay') if request.POST.get('payment_status') in ('with_pay', 'without_pay') else 'with_pay',
            hours=hours,
            leave_address=request.POST.get('leave_address', '').strip(),
            contact_no=request.POST.get('contact_no', '').strip(),
            comments=request.POST.get('comments', '').strip(),
            medical_certificate=certificate,
            recommender=recommender,
            created_by=request.user,
        )
    except Exception as e:
        return _toast_response(f'Error: {e}', '', 'error')
    _send_leave_update(leave, 'submitted', [request.user, recommender])
    return _toast_response('Leave application submitted. Your recommending officer has been notified.', reverse('cms:cms-leave'))


@login_required
def leave_admin_tab(request):
    if not request.user.is_admin and not LeaveRequest.objects.filter(recommender=request.user, status=LeaveRequest.Status.PENDING).exists():
        return _toast_response('Not Allowed', '', 'error')
    status_filter = request.GET.get('status', 'pending')
    all_leaves = LeaveRequest.objects.select_related('employee', 'leave_type', 'approved_by', 'recommender', 'recommended_by').all()
    if not request.user.is_admin:
        all_leaves = all_leaves.filter(recommender=request.user, status=LeaveRequest.Status.PENDING)
    
    pending_count = all_leaves.filter(status__in=[LeaveRequest.Status.PENDING, LeaveRequest.Status.RECOMMENDED]).count()
    recommended_count = all_leaves.filter(status=LeaveRequest.Status.RECOMMENDED).count()
    approved_count = all_leaves.filter(status=LeaveRequest.Status.APPROVED).count()
    rejected_count = all_leaves.filter(status=LeaveRequest.Status.REJECTED).count()

    leaves = all_leaves
    if status_filter:
        leaves = leaves.filter(status=status_filter)
    leaves = leaves.order_by('-created_at')

    return _tab_response(request, 'cms/leave_admin.html', {
        'leaves': leaves,
        'status_filter': status_filter,
        'pending_count': pending_count,
        'recommended_count': recommended_count,
        'approved_count': approved_count,
        'rejected_count': rejected_count,
        'is_leave_admin': request.user.is_admin,
        'user': request.user,
    })


@login_required
@require_POST
@transaction.atomic
def leave_approve(request, pk):
    leave = get_object_or_404(LeaveRequest.objects.select_related('employee','leave_type','recommender'), id=pk)
    action = request.POST.get('action')
    if action == 'recommend' and leave.recommender_id == request.user.id and leave.status == LeaveRequest.Status.PENDING:
        leave.status = LeaveRequest.Status.RECOMMENDED
        leave.recommended_by = request.user
        leave.recommended_at = timezone.now()
        leave.save(update_fields=['status','recommended_by','recommended_at','updated_at'])
        _send_leave_update(leave, 'recommended', [leave.employee] + list(User.objects.filter(is_active=True, is_admin=True)))
        msg = 'Leave application recommended for final approval.'
    elif action == 'approve' and request.user.is_admin and leave.status in [LeaveRequest.Status.PENDING, LeaveRequest.Status.RECOMMENDED]:
        leave.status = LeaveRequest.Status.APPROVED
        leave.approved_by = request.user
        leave.approved_at = timezone.now()
        leave.save(update_fields=['status', 'approved_by', 'approved_at'])
        _update_leave_balance(leave)
        sync_approved_leave_attendance(leave)
        _send_leave_update(leave, 'approved', [leave.employee])
        msg = 'Leave has been approved.'
    elif action == 'reject' and ((leave.recommender_id == request.user.id and leave.status == LeaveRequest.Status.PENDING) or (request.user.is_admin and leave.status in [LeaveRequest.Status.PENDING, LeaveRequest.Status.RECOMMENDED])):
        leave.status = LeaveRequest.Status.REJECTED
        leave.approved_by = request.user
        leave.approved_at = timezone.now()
        leave.rejection_reason = request.POST.get('rejection_reason', '')
        leave.save(update_fields=['status', 'approved_by', 'approved_at', 'rejection_reason'])
        _send_leave_update(leave, 'rejected', [leave.employee])
        msg = 'Leave application rejected.'
    else:
        return _toast_response('Wrong Action', '', 'error')
    return _toast_response(msg, reverse('cms:cms-leave-admin'))


@login_required
@require_POST
def leave_cancel(request, pk):
    leave = get_object_or_404(LeaveRequest, id=pk, employee=request.user)
    if leave.status not in [LeaveRequest.Status.PENDING, LeaveRequest.Status.RECOMMENDED]:
        return _toast_response('Only an application awaiting decision can be cancelled.', '', 'error')
    leave.status = LeaveRequest.Status.CANCELLED
    leave.save(update_fields=['status', 'updated_at'])
    _send_leave_update(leave, 'cancelled', [leave.recommender] + list(User.objects.filter(is_active=True, is_admin=True)))
    return _toast_response('Leave application cancelled.', reverse('cms:cms-leave'))


def _update_leave_balance(leave):
    recalculate_leave_balance(leave)


def _get_leave_balance(employee, leave_type, year):
    balance, created = LeaveBalance.objects.get_or_create(employee=employee, leave_type=leave_type, year=year,
        defaults={'total_days': leave_type.days_per_year, 'used_days': 0})
    if created and year > 2020 and leave_type.carry_forward:
        previous = LeaveBalance.objects.filter(employee=employee, leave_type=leave_type, year=year-1).first()
        if previous:
            carry = min(previous.remaining_days, Decimal(leave_type.carry_forward_cap or 60))
            balance.carried_days = max(carry, Decimal('0'))
            if leave_type.accrual_work_days:
                balance.total_days = balance.carried_days
            else:
                balance.total_days = Decimal(leave_type.days_per_year) + balance.carried_days
            balance.save(update_fields=['carried_days','total_days'])
    return balance


def _create_leave_notification(user, leave, title, message):
    if not user:
        return
    try:
        from apps.notifications.models import Notification
        Notification.objects.create(recipient=user, notification_type='Leave', title=title,
            message=f'{leave.employee.full_name} · {leave.leave_type.name} · {leave.start_date} – {leave.end_date}. {message}', link='/cms/leave-admin/')
    except Exception:
        logger.exception('Could not create leave notification')


def _send_leave_update(leave, event, recipients):
    labels = {'submitted':'New leave application', 'recommended':'Leave recommended', 'approved':'Leave approved', 'rejected':'Leave rejected', 'cancelled':'Leave cancelled'}
    state = labels.get(event, 'Leave update')
    text = (f"{state}\nEmployee: {leave.employee.full_name}\nLeave type: {leave.leave_type.name}\n"
            f"Dates: {leave.start_date} to {leave.end_date} ({leave.total_days} day(s))\n"
            f"Purpose: {leave.reason}\nPayment: {leave.get_payment_status_display()}\nStatus: {leave.get_status_display()}\n"
            f"Reviewer note: {leave.rejection_reason or '—'}\n\nOpen CMS: https://cms.channelone.news/cms/leave/")
    for user in {u.pk: u for u in recipients if u and u.pk}.values():
        _create_leave_notification(user, leave, state, text.replace('\n',' · '))
        if user.email:
            try:
                send_mail(f'{state} | Channel One CMS', text, None, [user.email], fail_silently=False)
            except Exception:
                logger.exception('Leave email could not be sent to user id %s', user.pk)


@login_required
@require_POST
def compensatory_holiday_save(request):
    try:
        worked_on = date.fromisoformat(request.POST.get('worked_on_date', ''))
        requested = date.fromisoformat(request.POST.get('requested_date', ''))
    except (TypeError, ValueError):
        return _toast_response('Enter both dates in the correct format.', '', 'error')
    today = timezone.localdate()
    identity = AttendanceEmployee.objects.filter(user=request.user).first()
    worked_record = Attendance.objects.filter(employee=identity, date=worked_on).first() if identity else None
    if not identity or not worked_record or not worked_record.clock_in or not worked_record.clock_out or worked_record.total_minutes <= 0:
        return _toast_response('A linked attendance record with first-in and last-out is required for the worked day.', '', 'error')
    if DutyRoster.objects.filter(employee=request.user, date=worked_on).exists():
        return _toast_response('The worked date has a duty roster, so it does not qualify as a rostered day off.', '', 'error')
    if worked_on >= today or requested <= worked_on or requested < today:
        return _toast_response('The worked date must be a past day off, and the alternative holiday must be today or a future date after it.', '', 'error')
    if LeaveRequest.objects.filter(employee=request.user, status__in=[LeaveRequest.Status.PENDING, LeaveRequest.Status.RECOMMENDED, LeaveRequest.Status.APPROVED], start_date__lte=requested, end_date__gte=requested).exists():
        return _toast_response('There is already a leave request for the alternative holiday date.', '', 'error')
    if CompensatoryHoliday.objects.filter(employee=request.user, worked_on_date=worked_on).exists():
        return _toast_response('This worked date already has an alternative-holiday request.', '', 'error')
    if CompensatoryHoliday.objects.filter(employee=request.user, requested_date=requested, status__in=[CompensatoryHoliday.Status.PENDING, CompensatoryHoliday.Status.APPROVED]).exists():
        return _toast_response('Another alternative-holiday request already uses this date.', '', 'error')
    comp = CompensatoryHoliday.objects.create(employee=request.user, worked_on_date=worked_on, requested_date=requested, reason=request.POST.get('reason', '').strip())
    recipients = list(User.objects.filter(is_active=True, is_admin=True))
    for recipient in recipients:
        if recipient.email:
            try:
                send_mail('Alternative holiday request | Channel One CMS', f'{request.user.full_name} requests an alternative holiday. Worked day: {worked_on}; requested day: {requested}. Please review it in Leave Administration.', None, [recipient.email], fail_silently=True)
            except Exception:
                logger.exception('Alternative holiday email failed')
    return _toast_response('Alternative-holiday request submitted for HR review.', reverse('cms:cms-leave'))


@login_required
def compensatory_holiday_admin_tab(request):
    if not request.user.is_admin:
        return _toast_response('Not Allowed', '', 'error')
    CompensatoryHoliday.objects.filter(status=CompensatoryHoliday.Status.APPROVED, requested_date__lt=timezone.localdate()).update(status=CompensatoryHoliday.Status.USED)
    requests = CompensatoryHoliday.objects.select_related('employee', 'reviewed_by').all()
    return _tab_response(request, 'cms/compensatory_holidays.html', {'requests': requests, 'user': request.user})


@login_required
@require_POST
def compensatory_holiday_action(request, pk):
    if not request.user.is_admin:
        return _toast_response('Not Allowed', '', 'error')
    comp = get_object_or_404(CompensatoryHoliday.objects.select_related('employee'), pk=pk)
    action = request.POST.get('action')
    if comp.status != CompensatoryHoliday.Status.PENDING or action not in ('approve', 'reject'):
        return _toast_response('This request has already been processed.', reverse('cms:cms-compoff-admin'))
    if action == 'approve':
        identity = AttendanceEmployee.objects.filter(user=comp.employee).first()
        worked = Attendance.objects.filter(employee=identity, date=comp.worked_on_date).first() if identity else None
        if not worked or not worked.clock_in or not worked.clock_out or worked.total_minutes <= 0 or DutyRoster.objects.filter(employee=comp.employee, date=comp.worked_on_date).exists():
            return _toast_response('Approval blocked: the worked date no longer qualifies as an attended rostered day off.', reverse('cms:cms-compoff-admin'))
        if LeaveRequest.objects.filter(employee=comp.employee, status=LeaveRequest.Status.APPROVED, start_date__lte=comp.requested_date, end_date__gte=comp.requested_date).exists():
            return _toast_response('Approval blocked: approved leave already covers the alternative date.', reverse('cms:cms-compoff-admin'))
        if CompensatoryHoliday.objects.filter(employee=comp.employee, requested_date=comp.requested_date, status=CompensatoryHoliday.Status.APPROVED).exclude(pk=comp.pk).exists():
            return _toast_response('Approval blocked: another alternative holiday already uses this date.', reverse('cms:cms-compoff-admin'))
        try:
            with transaction.atomic():
                comp.status = CompensatoryHoliday.Status.APPROVED
                comp.reviewed_by = request.user
                comp.reviewed_at = timezone.now()
                comp.review_note = request.POST.get('review_note', '').strip()[:500]
                comp.save(update_fields=['status', 'reviewed_by', 'reviewed_at', 'review_note', 'updated_at'])
                sync_compensatory_holiday_attendance(comp)
        except ValueError as exc:
            return _toast_response(str(exc), reverse('cms:cms-compoff-admin'))
        msg = 'Alternative holiday approved and added to attendance.'
    else:
        comp.status = CompensatoryHoliday.Status.REJECTED
        comp.reviewed_by = request.user
        comp.reviewed_at = timezone.now()
        comp.review_note = request.POST.get('review_note', '').strip()[:500]
        comp.save(update_fields=['status', 'reviewed_by', 'reviewed_at', 'review_note', 'updated_at'])
        msg = 'Alternative-holiday request rejected.'
    employee = comp.employee
    if employee.email:
        send_mail('Alternative holiday update | Channel One CMS', f'Your alternative-holiday request for {comp.requested_date} is {comp.get_status_display()}. {comp.review_note}', None, [employee.email], fail_silently=True)
    return _toast_response(msg, reverse('cms:cms-compoff-admin'))


# ─── Leave Balance Management ───────────────────────────────────

@login_required
def leave_balances_tab(request):
    if not request.user.is_admin:
        return _toast_response('Not Allowed', '', 'error')
    year_param = request.GET.get('year')
    try:
        year = int(year_param) if year_param else timezone.now().year
    except (ValueError, TypeError):
        year = timezone.now().year
    leave_types = LeaveType.objects.filter(is_active=True).order_by('sort_order')
    employees = User.objects.filter(is_active=True).order_by('full_name')
    for employee in employees:
        for leave_type in leave_types:
            _get_leave_balance(employee, leave_type, year)
    balances = LeaveBalance.objects.filter(year=year).select_related('employee', 'leave_type')
    balance_map = {}
    for b in balances:
        emp_key = b.employee_id
        lt_key = b.leave_type_id
        if emp_key not in balance_map:
            balance_map[emp_key] = {}
        balance_map[emp_key][lt_key] = b
    prev_year = year - 1
    next_year = year + 1
    pending_map = {}
    for row in LeaveRequest.objects.filter(start_date__year=year, status__in=[LeaveRequest.Status.PENDING, LeaveRequest.Status.RECOMMENDED]).values('employee_id','leave_type_id').annotate(total=Sum('total_days')):
        pending_map.setdefault(row['employee_id'], {})[row['leave_type_id']] = row['total']
    for balance in balances:
        balance.pending_days = pending_map.get(balance.employee_id, {}).get(balance.leave_type_id, Decimal('0'))
        balance.available_days = balance.remaining_days - balance.pending_days
    return _tab_response(request, 'cms/leave_balances.html', {
        'year': year,
        'prev_year': prev_year,
        'next_year': next_year,
        'leave_types': leave_types,
        'employees': employees,
        'balance_map': balance_map,
        'pending_map': pending_map,
        'user': request.user,
    })


@login_required
def leave_balances_export(request):
    if not request.user.is_admin:
        return _toast_response('Not Allowed', '', 'error')
    try:
        year = int(request.GET.get('year') or timezone.localdate().year)
    except (TypeError, ValueError):
        year = timezone.localdate().year
    leave_types = list(LeaveType.objects.filter(is_active=True).order_by('sort_order'))
    employees = User.objects.filter(is_active=True).order_by('full_name')
    pending_rows = LeaveRequest.objects.filter(start_date__year=year, status__in=[LeaveRequest.Status.PENDING, LeaveRequest.Status.RECOMMENDED]).values('employee_id', 'leave_type_id').annotate(total=Sum('total_days'))
    pending_map = {(row['employee_id'], row['leave_type_id']): row['total'] for row in pending_rows}
    rows = []
    for employee in employees:
        for leave_type in leave_types:
            balance = _get_leave_balance(employee, leave_type, year)
            pending = pending_map.get((employee.id, leave_type.id), Decimal('0'))
            available = balance.total_days - balance.used_days - balance.encashed_days
            rows.append((employee.office_id, employee.full_name, employee.designation, leave_type.name, year, balance.total_days, balance.carried_days, balance.used_days, pending, balance.encashed_days, available))
    return _csv_response(f'channel-one-leave-entitlement-{year}.csv', ['Employee ID', 'Employee Name', 'Designation', 'Leave Type', 'Year', 'Entitled Days', 'Carry Forward', 'Used Days', 'Pending Days', 'Encashed Days', 'Available Days'], rows)


@login_required
@require_POST
def leave_balance_save(request):
    if not request.user.is_admin:
        return _toast_response('Not Allowed', '', 'error')
    employee_id = request.POST.get('employee_id')
    leave_type_id = request.POST.get('leave_type_id')
    year = request.POST.get('year')
    total_days = request.POST.get('total_days')
    carried_days = request.POST.get('carried_days', '0')
    encashed_days = request.POST.get('encashed_days', '0')
    days_worked = request.POST.get('days_worked', '0')
    if not all([employee_id, leave_type_id, year]):
        return _toast_response('Employee, leave type and year are required.', '', 'error')
    try:
        year = int(year)
        leave_type = LeaveType.objects.get(id=leave_type_id)
        total_days = Decimal(total_days or '0')
        carried_days = Decimal(carried_days or '0')
        encashed_days = Decimal(encashed_days or '0')
        days_worked = int(days_worked or 0)
        if min(total_days, carried_days, encashed_days) < 0 or days_worked < 0:
            return _toast_response('Days cannot be negative.', '', 'error')
        leave_type = LeaveType.objects.get(id=leave_type_id)
        if leave_type.accrual_work_days:
            total_days = carried_days + Decimal(days_worked // leave_type.accrual_work_days)
    except (ValueError, TypeError, InvalidOperation, LeaveType.DoesNotExist):
        return _toast_response('Invalid values.', '', 'error')
    balance, created = LeaveBalance.objects.update_or_create(
        employee_id=employee_id,
        leave_type_id=leave_type_id,
        year=year,
        defaults={'total_days': total_days, 'carried_days':carried_days,'encashed_days':encashed_days,'days_worked':days_worked},
    )
    action = 'created' if created else 'updated'
    return _toast_response(f'Balance {action} ({total_days} days).', reverse('cms:cms-leave-balances'))


# ─── Leave Type Management ──────────────────────────────────────

@login_required
def leave_types_tab(request):
    if not request.user.is_admin:
        return _toast_response('Not Allowed', '', 'error')
    leave_types = LeaveType.objects.all().order_by('sort_order')
    return _tab_response(request, 'cms/leave_types.html', {
        'leave_types': leave_types,
        'user': request.user,
    })


@login_required
@require_POST
def leave_type_save(request):
    if not request.user.is_admin:
        return _toast_response('Not Allowed', '', 'error')
    lt_id = request.POST.get('lt_id', '').strip()
    name = request.POST.get('name', '').strip()
    code = request.POST.get('code', '').strip().upper()
    days = request.POST.get('days_per_year', '').strip()
    carry = request.POST.get('carry_forward') == 'on'
    approval = request.POST.get('requires_approval') == 'on'
    medical = request.POST.get('requires_medical_certificate') == 'on'
    try:
        accrual = int(request.POST.get('accrual_work_days') or 0)
        carry_cap = int(request.POST.get('carry_forward_cap') or 60)
    except (ValueError, TypeError):
        return _toast_response('Invalid leave accrual settings.', '', 'error')
    sort = request.POST.get('sort_order', '0').strip()
    is_active = request.POST.get('is_active') == 'on'
    if not all([name, code, days]):
        return _toast_response('Name, code, and days per year are required.', '', 'error')
    try:
        days = int(days)
        sort = int(sort) if sort else 0
    except (ValueError, TypeError):
        return _toast_response('Invalid number.', '', 'error')
    if lt_id:
        try:
            lt = LeaveType.objects.get(id=lt_id)
            lt.name = name; lt.code = code; lt.days_per_year = days
            lt.carry_forward = carry; lt.requires_approval = approval
            lt.accrual_work_days = accrual; lt.carry_forward_cap = carry_cap
            lt.requires_medical_certificate = medical
            lt.sort_order = sort; lt.is_active = is_active
            lt.save()
            return _toast_response(f'Leave type "{name}" updated.', reverse('cms:cms-leave-types'))
        except LeaveType.DoesNotExist:
            return _toast_response('Not found.', '', 'error')
    else:
        if LeaveType.objects.filter(code=code).exists():
            return _toast_response(f'Code "{code}" already exists.', '', 'error')
        LeaveType.objects.create(
            name=name, code=code, days_per_year=days,
            carry_forward=carry, requires_approval=approval,
            sort_order=sort, is_active=is_active,
            accrual_work_days=accrual, carry_forward_cap=carry_cap,
            requires_medical_certificate=medical,
        )
        return _toast_response(f'Leave type "{name}" created.', reverse('cms:cms-leave-types'))


@login_required
@require_POST
def leave_type_delete(request, pk):
    if not request.user.is_admin:
        return _toast_response('Not Allowed', '', 'error')
    try:
        lt = LeaveType.objects.get(id=pk)
        if lt.leave_requests.exists():
            return _toast_response('Cannot delete leave type with existing requests. Deactivate it instead.', '', 'error')
        name = lt.name
        lt.delete()
        return _toast_response(f'Leave type "{name}" deleted.', reverse('cms:cms-leave-types'))
    except LeaveType.DoesNotExist:
        return _toast_response('Not found.', '', 'error')


# --- Digital Scripts and Assignments (restored from 9cc0821^) ---

def _apply_web_fields(script, request):
    """Read the website-publishing fields off a script form.

    Placement is validated against the model's own choices rather than trusted:
    an unknown value would be stored, pushed to the website, and silently
    ignored there, which looks to an editor like the setting did nothing.
    """
    script.category = request.POST.get('category', '') or ''
    script.web_body = request.POST.get('web_body', '') or ''
    script.seo_title = request.POST.get('seo_title', '')[:255]
    script.seo_description = request.POST.get('seo_description', '')[:320]
    script.image_caption = request.POST.get('image_caption', '') or ''

    placement = (request.POST.get('placement') or 'section').strip()
    valid = {choice for choice, _ in Script.PLACEMENT_CHOICES}
    script.placement = placement if placement in valid else 'section'

    if request.FILES.get('featured_image'):
        script.featured_image = request.FILES['featured_image']


@login_required
def scripts_tab(request):
    now = timezone.now()
    qs = Script.objects.filter(deleted_at__isnull=True).select_related('writer', 'approved_by', 'assignment')
    my_qs = qs.filter(writer=request.user)
    today_assignments = Assignment.objects.filter(
        assign_date=timezone.now().date(),
        deleted_at__isnull=True,
    ).select_related('reporter_user', 'member').order_by('created_at')

    if request.GET.get('export') == 'csv':
        rows = []
        for sc in qs.order_by('-script_date', '-created_at'):
            rows.append([
                sc.script_date.strftime('%Y-%m-%d'),
                sc.writer.username,
                sc.headline or '',
                sc.get_source_display(),
                sc.district or '',
                sc.get_status_display(),
            ])
        return _csv_response(
            'scripts.csv',
            ['The Date', 'The Writer', 'The Headline', 'The Source', 'District', 'Status'],
            rows,
        )

    try:
        page = max(1, int(request.GET.get('page', 1)))
    except (ValueError, TypeError):
        page = 1
    page_size = 20
    offset = (page - 1) * page_size
    scripts_list = list(qs.order_by('-script_date', '-created_at')[offset:offset + page_size + 1])
    has_more = len(scripts_list) > page_size
    if has_more:
        scripts_list = scripts_list[:page_size]

    ctx = {
        'scripts': scripts_list,
        'today_assignments': today_assignments,
        'user': request.user,
        'page': page,
        'has_more': has_more,
    }

    if page == 1:
        stats = {
            'total': qs.count(),
            'my_total': my_qs.count(),
            'my_today': my_qs.filter(script_date=now.date()).count(),
            'my_month': my_qs.filter(script_date__year=now.year, script_date__month=now.month).count(),
            'pending': qs.filter(status='pending').count(),
        }
        ctx['stats'] = stats

    return _tab_response(request, 'cms/scripts.html', ctx)


@login_required
def script_detail(request, pk):
    script = get_object_or_404(Script.objects.select_related('writer', 'approved_by', 'assignment'), id=pk, deleted_at__isnull=True)
    edit_history = script.edit_history.select_related('editor').all()[:20]
    return render(request, 'cms/script_detail.html', {
        'script': script,
        'web_publish_missing': script.web_ready(),
        'edit_history': edit_history,
        'user': request.user,
    })


@login_required
def new_script_tab(request):
    today_assignments = Assignment.objects.filter(
        assign_date=timezone.now().date(),
        deleted_at__isnull=True,
    ).select_related('reporter_user', 'member').order_by('created_at')
    return _tab_response(request, 'cms/new_script.html', {
        'today': timezone.now().strftime('%Y-%m-%d'),
        'today_assignments': today_assignments,
        'user': request.user,
        'placement_choices': Script.PLACEMENT_CHOICES,
        'placement_categories': Script.CATEGORY_CHOICES,
    })


@login_required
def save_script(request):
    if request.method == 'POST':
        assignment_id = request.POST.get('assignment_id', '')
        if assignment_id and not Assignment.objects.filter(id=assignment_id, deleted_at__isnull=True).exists():
            return _toast_response('Referenced assignment not found.', '', 'error')
        script_date = request.POST.get('script_date')
        try:
            parsed_date = datetime.strptime(script_date, '%Y-%m-%d').date() if script_date else None
            if parsed_date and parsed_date > timezone.now().date():
                return _toast_response('Script date cannot be in the future.', '', 'error')
        except (ValueError, TypeError):
            return _toast_response('Invalid date format.', '', 'error')
        headline = request.POST.get('headline', '').strip()
        if not headline:
            return _toast_response('Headline is required.', '', 'error')
        if not parsed_date:
            return _toast_response('Script date is required.', '', 'error')
        script_id = request.POST.get('script_id', '')
        if script_id:
            script = get_object_or_404(Script, id=script_id, deleted_at__isnull=True)
            if not _is_owner_or_admin(request.user, script):
                return _toast_response('You do not have permission to edit this script.', '', 'error')
            old_headline = script.headline
            old_body = script.body
            was_approved = script.status == 'approved'
            script.script_date = parsed_date
            script.headline = headline
            script.source = request.POST.get('source', '')
            script.district = request.POST.get('district', '')
            script.district_reporter = request.POST.get('district_reporter', '')
            script.body = request.POST.get('body', '')
            script.reporter_name = request.POST.get('reporter_name', '')
            script.hashtags = request.POST.get('hashtags', '')
            script.keywords = request.POST.get('keywords', '')
            script.description = request.POST.get('description', '')
            script.special_note = request.POST.get('special_note', '')
            script.assignment_id = assignment_id or None
            _apply_web_fields(script, request)
            script.updated_by = request.user
            if was_approved:
                script.status = 'draft'
            script.save()
            if old_headline != script.headline or old_body != script.body:
                ScriptEditHistory.objects.create(
                    script=script,
                    headline=old_headline,
                    body=old_body,
                    editor=request.user,
                    change_summary=request.POST.get('change_summary', ''),
                    created_by=request.user,
                    updated_by=request.user,
                )
            if was_approved:
                return _toast_response('Script updated and reset to draft for re-approval.', reverse('cms:cms-scripts'))
            return _toast_response('Script updated successfully.', reverse('cms:cms-scripts'))
        new_script = Script(
            script_date=parsed_date,
            headline=headline,
            source=request.POST.get('source', ''),
            writer=request.user,
            district=request.POST.get('district', ''),
            district_reporter=request.POST.get('district_reporter', ''),
            body=request.POST.get('body', ''),
            reporter_name=request.POST.get('reporter_name', ''),
            hashtags=request.POST.get('hashtags', ''),
            keywords=request.POST.get('keywords', ''),
            description=request.POST.get('description', ''),
            special_note=request.POST.get('special_note', ''),
            assignment_id=assignment_id or None,
            created_by=request.user,
            updated_by=request.user,
        )
        _apply_web_fields(new_script, request)
        new_script.save()
        return redirect('cms:cms-scripts')
    return redirect('cms:cms-scripts')


@login_required
def edit_script(request, pk):
    script = get_object_or_404(Script, id=pk, deleted_at__isnull=True)
    if not _is_owner_or_admin(request.user, script):
        return _toast_response('You do not have permission to edit this script.', '', 'error')
    today_assignments = Assignment.objects.filter(
        assign_date=timezone.now().date(),
        deleted_at__isnull=True,
    ).select_related('reporter_user', 'member').order_by('created_at')
    return render(request, 'cms/edit_script.html', {
        'script': script,
        'today': timezone.now().strftime('%Y-%m-%d'),
        'today_assignments': today_assignments,
        'user': request.user,
        'placement_choices': Script.PLACEMENT_CHOICES,
        'placement_categories': Script.CATEGORY_CHOICES,
    })


@login_required
def submit_script(request, pk):
    script = get_object_or_404(Script, id=pk, deleted_at__isnull=True)
    if request.method == 'POST':
        if script.writer != request.user and not request.user.is_admin:
            return _toast_response('You cannot submit this script.', '', 'error')
        if script.status not in ('draft',):
            return _toast_response('Only draft scripts can be submitted.', '', 'error')
        script.status = 'pending'
        script.updated_by = request.user
        script.save()
        return _toast_response('Script submitted for approval.', reverse('cms:cms-scripts'))
    return redirect('cms:cms-scripts')


@login_required
def approve_script(request, pk):
    script = get_object_or_404(Script, id=pk, deleted_at__isnull=True)
    if request.method == 'POST':
        if not request.user.is_admin:
            return _toast_response('Only admins can approve scripts.', '', 'error')
        if script.status not in ('pending', 'draft'):
            return _toast_response('Only pending or draft scripts can be approved.', '', 'error')
        script.status = 'approved'
        script.approved_by = request.user
        script.approved_at = timezone.now()
        script.updated_by = request.user
        script.save()
        return _toast_response('Script approved successfully.', reverse('cms:cms-scripts'))
    return redirect('cms:cms-scripts')


@login_required
@require_POST
def publish_script_to_website(request, pk):
    script = get_object_or_404(Script, id=pk, deleted_at__isnull=True)
    if not request.user.is_admin:
        return _toast_response('Only admins can publish to the website.', '', 'error')
    if script.status not in ('approved', 'published'):
        return _toast_response('Approve this script before publishing it to the website.', '', 'error')

    from apps.scripts.publisher import publish
    was_live = script.is_live
    ok, detail = publish(script)
    if ok:
        action = 'updated on' if was_live else 'published to'
        return _toast_response(
            f'Article {action} channelone.news.',
            reverse('cms:cms-script-detail', kwargs={'pk': script.id}),
        )
    return _toast_response(
        f'Website publishing failed: {detail}',
        reverse('cms:cms-script-detail', kwargs={'pk': script.id}),
        'error',
    )


@login_required
def reject_script(request, pk):
    script = get_object_or_404(Script, id=pk, deleted_at__isnull=True)
    if request.method == 'POST':
        if not request.user.is_admin:
            return _toast_response('Only admins can reject scripts.', '', 'error')
        if script.status != 'pending':
            return _toast_response('Only pending scripts can be rejected.', '', 'error')
        script.status = 'draft'
        script.updated_by = request.user
        script.save()
        return _toast_response('Script rejected and returned to draft.', reverse('cms:cms-scripts'))
    return redirect('cms:cms-scripts')


@login_required
@require_POST
def delete_script(request, pk):
    script = get_object_or_404(Script, id=pk, deleted_at__isnull=True)
    if not request.user.is_admin:
        return _toast_response('Only admins can delete scripts.', '', 'error')
    if script.is_live:
        from apps.scripts.publisher import retract
        ok, detail = retract(script)
        if not ok:
            return _toast_response(
                f'Could not remove the live article from channelone.news: {detail}. The CMS item was kept.',
                reverse('cms:cms-script-detail', kwargs={'pk': script.id}), 'error',
            )
    script.soft_delete(user=request.user)
    return _toast_response('Script deleted successfully.', reverse('cms:cms-scripts'))


# ─── User Management (Admin) ────────────────────────────────


@login_required
def assignments_tab(request):
    today = timezone.now().date()
    day_param = request.GET.get('day')
    if day_param:
        try:
            day_date = datetime.strptime(day_param, '%Y-%m-%d').date()
        except ValueError:
            day_date = today
    else:
        day_date = today

    stats_qs = Assignment.objects.filter(deleted_at__isnull=True)
    now = timezone.now()
    active_users = User.objects.filter(is_active=True).order_by('full_name')

    if request.GET.get('export') == 'csv':
        csv_qs = Assignment.objects.filter(deleted_at__isnull=True).select_related('member', 'reporter_user')
        rows = []
        for a in csv_qs.order_by('-assign_date', '-created_at'):
            rows.append([
                a.assign_date.strftime('%Y-%m-%d'),
                a.caption,
                a.district or '',
                a.reporter,
                a.get_status_display(),
                a.source_link or '',
            ])
        return _csv_response(
            'assignments.csv',
            ['The Date', 'Caption', 'District', 'Reporter', 'Status', 'Source Link'],
            rows,
        )

    assignments_list = Assignment.objects.filter(
        deleted_at__isnull=True, assign_date=day_date
    ).select_related('member', 'reporter_user').order_by('-created_at')

    prev_day = day_date - timedelta(days=1)
    next_day = day_date + timedelta(days=1)

    ctx = {
        'assignments': assignments_list,
        'day_date': day_date,
        'prev_day': prev_day.isoformat(),
        'next_day': next_day.isoformat(),
        'is_today': day_date == today,
        'today': today,
        'user': request.user,
        'active_users': active_users,
        'stats': {
            'total': stats_qs.count(),
            'today': stats_qs.filter(assign_date=today).count(),
            'this_month': stats_qs.filter(assign_date__year=now.year, assign_date__month=now.month).count(),
            'done': stats_qs.filter(status='Done').count(),
        },
    }

    return _tab_response(request, 'cms/assignments.html', ctx)


def _set_assignment_reporter(assignment, reporter_user_id, reporter_name):
    if reporter_user_id:
        try:
            ru = User.objects.get(id=reporter_user_id, is_active=True)
            assignment.reporter_user = ru
            assignment.reporter = reporter_name or ''
            return
        except User.DoesNotExist:
            pass
    assignment.reporter_user = None
    assignment.reporter = reporter_name or ''


@login_required
def save_assignment(request):
    if request.method == 'POST':
        assignment_id = request.POST.get('assignment_id', '')
        reporter_user_id = request.POST.get('reporter_user', '')
        reporter_name = request.POST.get('reporter', '').strip()

        assign_date = request.POST.get('assign_date')
        caption = request.POST.get('caption')
        source_link = request.POST.get('source_link', '')
        district = request.POST.get('district', '')

        try:
            parsed_date = datetime.strptime(assign_date, '%Y-%m-%d').date() if assign_date else None
            if parsed_date and parsed_date > timezone.now().date():
                return _toast_response('Assign date cannot be in the future.', '', 'error')
        except (ValueError, TypeError):
            return _toast_response('Invalid date format.', '', 'error')

        if not caption:
            return _toast_response('Caption is required.', '', 'error')
        if not parsed_date:
            return _toast_response('Assign date is required.', '', 'error')

        if assignment_id:
            assignment = get_object_or_404(Assignment, id=assignment_id, deleted_at__isnull=True)
            if not _is_owner_or_admin(request.user, assignment):
                return _toast_response('You do not have permission to edit this assignment.', '', 'error')
            assignment.assign_date = parsed_date
            assignment.caption = caption
            assignment.source_link = source_link
            assignment.district = district
            _set_assignment_reporter(assignment, reporter_user_id, reporter_name)
            assignment.updated_by = request.user
            assignment.save()
            return _toast_response('Assignment updated successfully.', reverse('cms:cms-assignments'))
        data = {
            'assign_date': parsed_date,
            'caption': caption,
            'source_link': source_link,
            'district': district,
            'member': request.user,
            'created_by': request.user,
            'updated_by': request.user,
        }
        if reporter_user_id:
            try:
                ru = User.objects.get(id=reporter_user_id, is_active=True)
                data['reporter_user'] = ru
                data['reporter'] = reporter_name or ''
            except User.DoesNotExist:
                data['reporter'] = reporter_name or ''
        else:
            data['reporter'] = reporter_name or ''
        try:
            Assignment.objects.create(**data)
        except Exception as e:
            return _toast_response(f'Error saving assignment: {str(e)[:100]}', reverse('cms:cms-assignments'), type='error')
        return _toast_response('Assignment saved successfully.', reverse('cms:cms-assignments'))
    return redirect(reverse('cms:cms-assignments'))


@login_required
def edit_assignment(request, pk):
    assignment = get_object_or_404(Assignment, id=pk, deleted_at__isnull=True)
    if not _is_owner_or_admin(request.user, assignment):
        return _toast_response('You do not have permission to edit this assignment.', '', 'error')
    now = timezone.now()
    today = now.date()
    qs = Assignment.objects.filter(deleted_at__isnull=True).select_related('member', 'reporter_user')
    active_users = User.objects.filter(is_active=True).order_by('full_name')
    stats_qs = Assignment.objects.filter(deleted_at__isnull=True)
    stats = {
        'total': stats_qs.count(),
        'today': stats_qs.filter(assign_date=today).count(),
        'this_month': stats_qs.filter(assign_date__year=now.year, assign_date__month=now.month).count(),
        'done': stats_qs.filter(status='Done').count(),
    }
    prev_day = today - timedelta(days=1)
    next_day = today + timedelta(days=1)
    return _tab_response(request, 'cms/assignments.html', {
        'assignments': Assignment.objects.filter(
            deleted_at__isnull=True, assign_date=today
        ).select_related('member', 'reporter_user').order_by('-created_at'),
        'edit_assignment': assignment,
        'stats': stats,
        'day_date': today,
        'prev_day': prev_day.isoformat(),
        'next_day': next_day.isoformat(),
        'is_today': True,
        'today': today,
        'user': request.user,
        'active_users': active_users,
    })


@login_required
@require_POST
def delete_assignment(request, pk):
    assignment = get_object_or_404(Assignment, id=pk, deleted_at__isnull=True)
    if not _is_owner_or_admin(request.user, assignment):
        return _toast_response('You do not have permission to delete this assignment.', '', 'error')
    assignment.soft_delete(user=request.user)
    return _toast_response('Assignment deleted successfully.', reverse('cms:cms-assignments'))


# ─── Phase 1: HTMX replacements for JSON-API endpoints ───────────────


@login_required
def update_assignment_status(request, pk):
    assignment = get_object_or_404(Assignment, id=pk, deleted_at__isnull=True)
    if request.method == 'POST':
        if not (request.user.is_admin or request.user.is_superuser or str(assignment.member_id) == str(request.user.id)):
            return _toast_response('You do not have permission to change this assignment status.', '', 'error')
        new_status = request.POST.get('status', '')
        valid = [s[0] for s in Assignment.STATUS_CHOICES]
        if new_status in valid:
            assignment.status = new_status
            assignment.updated_by = request.user
            assignment.save()
            labels = dict(Assignment.STATUS_CHOICES)
            return _toast_response(
                'Status updated: %s' % labels.get(new_status, new_status),
                reverse('cms:cms-assignments')
            )
        return _toast_response('Invalid status value.', '', 'error')
    return redirect(reverse('cms:cms-assignments'))


@login_required
def view_assignment(request, pk):
    assignment = get_object_or_404(
        Assignment.objects.select_related('member', 'reporter_user'),
        id=pk, deleted_at__isnull=True,
    )
    content_items = assignment.content_list_items.filter(deleted_at__isnull=True).select_related('member')[:20]
    scripts = assignment.scripts.filter(deleted_at__isnull=True).select_related('writer')[:20]
    audio_items = assignment.audio_items.filter(deleted_at__isnull=True).select_related('member')[:20]
    packages = assignment.final_packages.filter(deleted_at__isnull=True).select_related('member')[:20]
    entries = assignment.content_entries.filter(deleted_at__isnull=True).select_related('member')[:20]

    return _tab_response(request, 'cms/assignment_detail.html', {
        'assignment': assignment,
        'content_items': content_items,
        'scripts': scripts,
        'audio_items': audio_items,
        'packages': packages,
        'entries': entries,
        'user': request.user,
    })

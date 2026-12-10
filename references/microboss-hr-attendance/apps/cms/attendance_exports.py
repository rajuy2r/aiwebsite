from concurrent.futures import ThreadPoolExecutor
from datetime import date
from hashlib import sha256
from pathlib import Path
from threading import BoundedSemaphore
from time import time
from uuid import uuid4

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import connections
from django.http import FileResponse, HttpResponse, HttpResponseForbidden
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from .views import build_monthly_attendance_zip, logger
from apps.hr.models import AttendanceEmployee

_exporter = ThreadPoolExecutor(max_workers=1, thread_name_prefix='attendance-export')
_slot = BoundedSemaphore(1)
_salt = 'cms.monthly-attendance-export'
_lifetime = 30 * 60


def _directory():
    instance = sha256(str(settings.BASE_DIR).encode()).hexdigest()[:20]
    directory = Path.home() / '.cache' / f'channelone-attendance-{instance}'
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.chmod(0o700)
    return directory


def _prune(directory):
    cutoff = time() - _lifetime
    for path in directory.iterdir():
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            continue


def _build(path, start_date, user):
    working = path.with_suffix('.tmp')
    try:
        with working.open('xb') as archive:
            working.chmod(0o600)
            build_monthly_attendance_zip(archive, start_date, user)
        working.replace(path.with_suffix('.zip'))
    except Exception:
        logger.exception('Monthly attendance export failed')
        working.unlink(missing_ok=True)
        path.with_suffix('.failed').touch(mode=0o600)
    finally:
        connections.close_all()
        _slot.release()


@login_required
@require_POST
@never_cache
def start(request):
    if not request.user.is_admin:
        return HttpResponseForbidden('Only attendance administrators can export all employee reports.')
    month = request.POST.get('month', '')
    try:
        start_date = date.fromisoformat(f'{month}-01')
        if month != start_date.isoformat()[:7] or start_date.year == date.max.year:
            raise ValueError
    except ValueError:
        return HttpResponse('Select a valid report month (YYYY-MM).', status=400)
    if not AttendanceEmployee.objects.exists():
        return HttpResponse('No employees in the attendance directory.', status=404)

    directory = _directory()
    _prune(directory)
    if not _slot.acquire(blocking=False):
        return HttpResponse('An attendance export is already running. Please try again shortly.', status=503)
    try:
        job_id = uuid4().hex
        token = signing.dumps([job_id, str(request.user.pk), month], salt=_salt)
        _exporter.submit(_build, directory / job_id, start_date, request.user)
    except Exception:
        _slot.release()
        raise
    return redirect('cms:cms-attendance-export-status', token=token)


@login_required
@require_safe
@never_cache
def status(request, token):
    if not request.user.is_admin:
        return HttpResponseForbidden()
    try:
        job_id, user_id, month = signing.loads(token, salt=_salt, max_age=_lifetime)
    except signing.BadSignature:
        return HttpResponse('This export link is invalid or has expired.', status=404)
    if user_id != str(request.user.pk):
        return HttpResponseForbidden()
    directory = _directory()
    _prune(directory)
    path = directory / job_id
    if request.GET.get('download') == '1':
        try:
            archive = path.with_suffix('.zip').open('rb')
        except FileNotFoundError:
            return HttpResponse('The ZIP is not available. Go back to Attendance to try again.', status=404)
        return FileResponse(archive, as_attachment=True, filename=f'channel-one-attendance-{month}.zip',
                            content_type='application/zip')
    response = render(request, 'cms/attendance_export_status.html', {
        'month': month,
        'ready': path.with_suffix('.zip').is_file(),
        'failed': path.with_suffix('.failed').is_file(),
    })
    response['Referrer-Policy'] = 'no-referrer'
    return response

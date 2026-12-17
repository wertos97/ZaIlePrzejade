"""
HTTP request handler for MPK Kraków ticket calculator.
Serves static files and provides API endpoints.
"""

import gzip
import hashlib
import hmac
import html
import json
import math
import os
import re
import secrets
import shutil
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
from collections import deque, OrderedDict
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from http.server import SimpleHTTPRequestHandler

from .config import (
    APP_VERSION,
    APP_FIND_RATE_LIMIT_MAX,
    APP_FIND_RATE_LIMIT_WINDOW_SECONDS,
    APP_SESSION_COOKIE,
    APP_SESSION_MAX_AGE_SECONDS,
    APP_COLD_SEARCH_HOUR_MAX,
    APP_COLD_SEARCH_HOUR_WINDOW_SECONDS,
    APP_COLD_SEARCH_MINUTE_MAX,
    APP_COLD_SEARCH_MINUTE_WINDOW_SECONDS,
    BLOCKED_PATH_PREFIXES as _BLOCKED_PREFIXES,
    BLOCKED_PATHS as _BLOCKED_PATHS,
    BOT_GENERIC_MARKERS,
    BOT_LABELS,
    BOT_USER_AGENTS as _BOT_LIST,
    CSP_NONCE_BYTES,
    FAVICON_CACHE_MAX_AGE,
    GROUP_ID_PATTERN as _GROUP_ID_PATTERN_SRC,
    MAX_DISTANCE_PARAM_LENGTH,
    MAX_GROUP_ID_LENGTH as _MAX_GROUP_ID_LEN,
    MAX_CONCURRENT_REQUESTS,
    MAX_ROUTE_ID_LENGTH,
    MAX_STOP_ID_LENGTH,
    MEMORY_LIMIT_MB,
    OG_IMAGE_CACHE_MAX_AGE,
    PATHFINDING_EXECUTOR_WORKERS,
    PATHFINDING_QUEUE_SHED,
    PUBLIC_API_ENABLED,
    PUBLIC_BASE_URL,
    RATE_LIMIT_CLEANUP_INTERVAL_SECONDS,
    RATE_LIMIT_EXPENSIVE_MAX_REQUESTS as _RATE_LIMIT_EXPENSIVE_MAX,
    RATE_LIMIT_MAX_REQUESTS as _RATE_LIMIT_MAX,
    RATE_LIMIT_STALE_CUTOFF_MULTIPLIER,
    RATE_LIMIT_WINDOW_SECONDS as _RATE_LIMIT_WINDOW,
    SEARCH_MAX_QUERY_LENGTH,
    SEARCH_MAX_RESULTS,
    SEARCH_MIN_QUERY_LENGTH,
    SEARCH_PREFIX_MAX_LENGTH,
    STATIC_CACHE_MAX_AGE_UNVERSIONED,
    STATIC_CACHE_MAX_AGE_VERSIONED,
    STATS_RETENTION_DAYS,
    TILE_API_KEY,
    TILE_CACHE_MAX_AGE,
    TILE_CACHE_MAX_BYTES,
    TILE_CACHE_VERSION,
    TILE_UPSTREAM_TEMPLATE,
    TILE_UPSTREAM_TIMEOUT_SECONDS,
    TRUST_PROXY_HEADERS,
)
from . import data
from . import cost
from . import pathfinding
from . import admin_stats
from . import gtfs_update
from .admin_page import PANEL_PAGE
from .logging_config import get_logger

# Statystyki VPS (processed/stats.sqlite) — best-effort, przy błędzie moduł
# degraduje się do no-op. Bez pliku hasła cały panel /panel odpowiada 404.
# Retencja z config.py: zdarzenia starsze niż okno są usuwane (prywatność).
admin_stats.init(data.PROCESSED_DIR, retention_days=STATS_RETENTION_DAYS)

# GTFS outputs still git-tracked? Until the Phase-2 untrack, regenerating
# data would be silently reverted by autoupdate's `git reset --hard`.
# Static per process (repo layout never changes without a deploy+restart).
_GTFS_OUTPUTS_TRACKED = gtfs_update.outputs_tracked_in_git()

if not TILE_API_KEY:
    get_logger('mpk.server').warning(
        'TILE_API_KEY is not set — /api/tiles answers 502 until a free '
        'CARTO key is configured (https://carto.com/basemaps/apikey)')

_GROUP_ID_PATTERN = re.compile(_GROUP_ID_PATTERN_SRC)


def generate_nonce() -> str:
    """Generate a cryptographically secure nonce for CSP."""
    return secrets.token_urlsafe(CSP_NONCE_BYTES)


def _estimate_bold_text_width(text: str, font_size: float) -> float:
    """Approximate rendered width of `text` in Arial Bold at `font_size` px.

    Per-character em widths (Arial Bold metrics, rounded): digits 0.556,
    dots/spaces/slashes 0.278, lowercase/other letters 0.55. Only used
    to pick a font size — an exact measurement is impossible without a
    rendering engine.
    """
    width_em = 0.0
    for ch in text:
        if ch.isdigit():
            width_em += 0.556
        elif ch in ' .,:;/':
            width_em += 0.278
        else:
            # litery (w tym polskie znaki) — średnia dla Selawik/Segoe UI
            width_em += 0.55
    return width_em * font_size


def _format_normal_fare(value) -> str:
    """Normal fare only, formatted with the Polish decimal comma."""
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return ""
    return f"{amount:.2f}".replace(".", ",") + " zł"


def _extract_svg_inner(svg_content: str) -> str:
    """Strip the ROOT <svg> element from an SVG document, keeping its
    children for inlining into another SVG.

    Handles namespaced exports (e.g. Inkscape writes <svg:svg
    xmlns:svg="..."> with <svg:rect> children): both root-tag forms are
    removed and the `svg:` prefix is dropped, so the inlined fragment is
    valid inside the OG image's default SVG namespace (an unbound `svg:`
    prefix makes the whole document unparseable for <img>).
    """
    inner = re.sub(r'<svg(?::svg)?\b[^>]*>', '', svg_content, count=1)
    inner = re.sub(r'</svg:svg>\s*', '', inner)
    inner = re.sub(r'</svg>\s*', '', inner, count=1)
    inner = inner.replace('<svg:', '<').replace('</svg:', '</')
    return inner


def sanitize_svg(content: str) -> str:
    """Sanitize SVG content for safe embedding.

    Removes script elements, event handlers, javascript:/data: URLs,
    and other potentially dangerous content. Keeps only safe
    presentation elements.
    """
    if not content:
        return ''

    # Remove script elements entirely
    content = re.sub(r'<script\b[^>]*>.*?</script>', '', content, flags=re.IGNORECASE | re.DOTALL)
    content = re.sub(r'<script\b[^>]*/?>', '', content, flags=re.IGNORECASE)

    # Remove event handlers (onclick, onload, etc.) — covers quoted,
    # unquoted, and bare attribute values.
    content = re.sub(r'\s+on\w+\s*=\s*"[^"]*"', '', content, flags=re.IGNORECASE)
    content = re.sub(r"\s+on\w+\s*=\s*'[^']*'", '', content, flags=re.IGNORECASE)
    content = re.sub(r'\s+on\w+\s*=\s*[^\s>"\']+', '', content, flags=re.IGNORECASE)

    # Remove javascript: and data: URLs in href/xlink:href attributes
    content = re.sub(r'(?:href|xlink:href)\s*=\s*["\']javascript:[^"\']*["\']', 'href="#"', content, flags=re.IGNORECASE)
    content = re.sub(r'(?:href|xlink:href)\s*=\s*["\']data:[^"\']*["\']', 'href="#"', content, flags=re.IGNORECASE)

    # Remove style attributes that could contain expression() or behavior
    content = re.sub(r'style\s*=\s*["\'][^"\']*expression\s*\([^"\']*["\']', 'style=""', content, flags=re.IGNORECASE)
    content = re.sub(r'style\s*=\s*["\'][^"\']*behavior\s*\([^"\']*["\']', 'style=""', content, flags=re.IGNORECASE)

    # Remove foreignObject (can embed HTML)
    content = re.sub(r'<foreignObject\b[^>]*>.*?</foreignObject>', '', content, flags=re.IGNORECASE | re.DOTALL)
    content = re.sub(r'<foreignObject\b[^>]*/?>', '', content, flags=re.IGNORECASE)

    return content


# Thread pool for pathfinding with timeout support
_pathfinding_executor = ThreadPoolExecutor(
    max_workers=PATHFINDING_EXECUTOR_WORKERS, thread_name_prefix='pathfind')


def run_pathfinding_with_timeout(func, *args, timeout=25.0):
    """Run a pathfinding function with a hard timeout.

    Uses a thread pool executor to enforce wall-clock timeout. On timeout,
    a PRIVATE cancellation event is signalled so only this request's search
    stops — concurrent searches are unaffected.
    """
    # Peak shedding: when searches are already waiting in the executor
    # queue, a new request would sit there for tens of seconds and end in
    # a timeout anyway. Fail fast instead — the frontend retries 503s
    # automatically, and by the time it retries, earlier results are
    # cached (or in-flight dedup applies).
    if _pathfinding_executor._work_queue.qsize() >= PATHFINDING_QUEUE_SHED:
        return ('busy', None)

    cancel_event = threading.Event()

    def _runner():
        pathfinding.set_thread_cancel_event(cancel_event)
        try:
            return func(*args)
        finally:
            pathfinding.clear_thread_cancel_event()

    future = _pathfinding_executor.submit(_runner)
    try:
        return future.result(timeout=timeout)
    except FuturesTimeoutError:
        # The worker keeps running until its next checkpoint; the private
        # event makes it exit cooperatively without touching other searches.
        cancel_event.set()
        return None, f"Timeout: wyszukiwanie trwało zbyt długo (>{timeout}s)"
    except Exception as e:
        return None, f"Błąd wyszukiwania: {e}"


def _user_facing_error(error_msg):
    """Translate internal search errors into user-facing messages."""
    if not error_msg:
        return error_msg
    if error_msg.startswith(('Timeout:', 'Anulowano')):
        return 'Przekroczono czas wyszukiwania trasy. Spróbuj ponownie za chwilę.'
    return error_msg


# ============================================================
# Constants
# ============================================================
PUBLIC_DIR = os.path.realpath(data.PUBLIC_DIR)
_og_png_fallback_logged = False

# Serialized /api/find-route payloads. Hydration + json.dumps + gzip on every
# warm request is measurable on one core; this keeps the final bytes instead.
_ROUTE_JSON_CACHE_MAX = 128
_route_json_cache = OrderedDict()
_route_json_lock = threading.Lock()

BLOCKED_PREFIXES = _BLOCKED_PREFIXES
BLOCKED_PATHS = _BLOCKED_PATHS


def _route_json_key(from_stop: str, to_stop: str) -> tuple:
    feed = (data.feed_metadata or {}).get('version', '')
    return (from_stop, to_stop, feed)


def _route_json_get(from_stop: str, to_stop: str):
    key = _route_json_key(from_stop, to_stop)
    with _route_json_lock:
        entry = _route_json_cache.get(key)
        if entry is not None:
            _route_json_cache.move_to_end(key)
        return entry


def _route_json_put(from_stop: str, to_stop: str, entry) -> None:
    key = _route_json_key(from_stop, to_stop)
    with _route_json_lock:
        _route_json_cache[key] = entry
        _route_json_cache.move_to_end(key)
        while len(_route_json_cache) > _ROUTE_JSON_CACHE_MAX:
            _route_json_cache.popitem(last=False)


def _encode_json_pair(payload):
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    body_gz = gzip.compress(body, compresslevel=6) if len(body) > 1024 else body
    return body, body_gz


def _mode_summary(res):
    if not res:
        return None
    return {
        'dist': round(res.get('total_distance', 0.0), 2),
        'reg': res.get('cost_regular'),
        'red': res.get('cost_reduced'),
        # Ride count for the cheap-vs-convenient invariants checked in
        # the admin panel (cheap must not cost more, convenient must not
        # ride more).
        'rides': len(res.get('segments', [])),
    }


# ============================================================
# Input validation
# ============================================================


def validate_group_id(group_id: str) -> tuple[bool, str | None]:
    """Validate a stop group ID.

    Returns (is_valid, error_message). If valid, error_message is None.
    """
    if not group_id:
        return False, 'Missing group ID'
    if len(group_id) > _MAX_GROUP_ID_LEN:
        return False, 'Group ID too long'
    if not _GROUP_ID_PATTERN.match(group_id):
        return False, 'Invalid group ID format (expected group_<number>)'
    return True, None


def validate_distance(distance_str: str) -> tuple[bool, float | None, str | None]:
    """Validate and parse a distance parameter.

    Returns (is_valid, distance_value, error_message).
    """
    if not distance_str:
        return False, None, 'Missing distance parameter'
    if len(distance_str) > MAX_DISTANCE_PARAM_LENGTH:
        return False, None, 'Distance parameter too long'
    try:
        distance = float(distance_str)
    except (ValueError, TypeError):
        return False, None, 'Invalid distance parameter'
    if not math.isfinite(distance):
        return False, None, 'Invalid distance parameter'
    if distance < 0:
        distance = 0.0
    return True, distance, None


def validate_mode(mode: str) -> str:
    """Validate and normalize a route mode parameter."""
    if mode not in ('short', 'convenient', 'cheap'):
        return 'short'
    return mode


# ============================================================
# Rate limiting (token bucket per IP, O(1) amortized)
# Limits come from config.py — the single source of truth.
# ============================================================
_rate_limits = {}
_rate_limits_lock = threading.RLock()
_Rate_limit_cleanup_thread = None
_Rate_limit_cleanup_stop = threading.Event()

_APP_SESSION_SECRET = secrets.token_bytes(32)
_cold_search_lock = threading.Lock()
_cold_search_minute = deque()
_cold_search_hour = {}


def _start_rate_limit_cleanup():
    """Start the background thread for rate limit cleanup."""
    global _Rate_limit_cleanup_thread
    if _Rate_limit_cleanup_thread is not None:
        return
    _Rate_limit_cleanup_stop.clear()
    _Rate_limit_cleanup_thread = threading.Thread(
        target=_rate_limit_cleanup_loop,
        daemon=True,
        name='rate-limit-cleanup'
    )
    _Rate_limit_cleanup_thread.start()


def _rate_limit_cleanup_loop():
    """Background loop to clean up stale rate limit entries."""
    while not _Rate_limit_cleanup_stop.wait(RATE_LIMIT_CLEANUP_INTERVAL_SECONDS):
        try:
            _cleanup_stale_rate_limits()
        except Exception:
            pass  # Best effort


def _cleanup_stale_rate_limits():
    """Remove stale rate limit entries. Called from background thread."""
    now = time.time()
    stale_cutoff = now - _RATE_LIMIT_WINDOW * RATE_LIMIT_STALE_CUTOFF_MULTIPLIER
    with _rate_limits_lock:
        stale_ips = [
            k for k, v in _rate_limits.items()
            if (not v['normal'] or v['normal'][-1] < stale_cutoff)
            and (not v['expensive'] or v['expensive'][-1] < stale_cutoff)
        ]
        for k in stale_ips:
            del _rate_limits[k]


def _request_cookies(handler):
    """Parse the Cookie header into a dict (best-effort, never raises)."""
    try:
        cookies = {}
        for part in (handler.headers.get('Cookie', '') or '').split(';'):
            if '=' in part:
                k, v = part.split('=', 1)
                cookies[k.strip()] = v.strip()
        return cookies
    except Exception:
        return {}


def _is_operator(handler):
    """True when the request comes from the operator's own testing.

    Two independent signals (either excludes the request from stats):
      * a valid admin session cookie — testing in the browser where the
        panel is open needs zero configuration;
      * the opt-in `operator=1` cookie — set explicitly per device via
        the panel ("Wyklucz to urządzenie"), covers other browsers.
    Never raises; unknown → not operator (fail-open for stats).
    """
    try:
        cookies = _request_cookies(handler)
        if cookies.get('operator') == '1':
            return True
        return admin_stats.session_ok(cookies.get('admin_session'))
    except Exception:
        return False


def _classify_bot(user_agent):
    """Return a short bot/crawler label, or None for a normal browser.

    The raw User-Agent is not stored; only the label is written to stats.
    """
    ua = (user_agent or '').lower()
    for marker, label in BOT_LABELS:
        if marker in ua:
            return label
    if any(marker in ua for marker in BOT_GENERIC_MARKERS):
        return 'Inny bot'
    return None


def _get_client_ip(handler):
    """Get real client IP for rate limiting.

    Behind Cloudflare, CF-Connecting-IP is set by the edge and cannot be
    spoofed by the client. X-Real-IP remains a fallback for other proxies.
    X-Forwarded-For is deliberately NOT used because the client can set it
    to an arbitrary value, rotating rate-limit buckets on every request.
    """
    if TRUST_PROXY_HEADERS:
        real = handler.headers.get('CF-Connecting-IP', '')
        if real:
            return real.strip()
        real = handler.headers.get('X-Real-IP', '')
        if real:
            return real.strip()
    return handler.client_address[0] if handler.client_address else 'unknown'


def _rate_limit_ok(ip, expensive=False, limit=None, window=None):
    """Check rate limit. O(1) amortized — cleanup runs in background thread."""
    now = time.time()
    window = _RATE_LIMIT_WINDOW if window is None else window

    with _rate_limits_lock:
        buckets = _rate_limits.get(ip)
        if buckets is None:
            buckets = {'normal': deque(), 'expensive': deque()}
            _rate_limits[ip] = buckets

        key = 'expensive' if expensive else 'normal'
        timestamps = buckets[key]

        # Remove expired timestamps (O(1) amortized — each timestamp removed once)
        while timestamps and timestamps[0] < now - window:
            timestamps.popleft()

        max_requests = limit if limit is not None else (
            _RATE_LIMIT_EXPENSIVE_MAX if expensive else _RATE_LIMIT_MAX)
        if len(timestamps) >= max_requests:
            return False

        timestamps.append(now)

        return True


def _sign_app_session(issued: int, nonce: str) -> str:
    message = f"{issued}.{nonce}".encode('ascii', 'ignore')
    return hmac.new(_APP_SESSION_SECRET, message, hashlib.sha256).hexdigest()


def _new_app_session_value() -> str:
    issued = int(time.time())
    nonce = secrets.token_urlsafe(16)
    return f"{issued}.{nonce}.{_sign_app_session(issued, nonce)}"


def _verify_app_session(value):
    """Return the session nonce for a valid signed value, else None."""
    try:
        issued_s, nonce, signature = str(value).split('.', 2)
        issued = int(issued_s)
    except (TypeError, ValueError):
        return None
    now = time.time()
    if issued > now + 60 or now - issued > APP_SESSION_MAX_AGE_SECONDS:
        return None
    expected = _sign_app_session(issued, nonce)
    if not secrets.compare_digest(signature, expected):
        return None
    return nonce


def _app_session_nonce(handler):
    """Session nonce from the zip_session cookie, or None."""
    cookies = _request_cookies(handler)
    value = cookies.get(APP_SESSION_COOKIE)
    return _verify_app_session(value) if value else None


def _app_session_cookie_header(handler) -> str:
    value = _new_app_session_value()
    host = (handler.headers.get('Host', '') or '').split(':')[0].lower()
    secure = host not in ('127.0.0.1', 'localhost', '::1', '[::1]')
    header = (
        f"{APP_SESSION_COOKIE}={value}; Path=/; HttpOnly; SameSite=Lax; "
        f"Max-Age={APP_SESSION_MAX_AGE_SECONDS}")
    if secure:
        header += '; Secure'
    return header


def _allow_cold_search(session_nonce, client_ip):
    """Check global/per-session cold-search budgets for /_app/find-route.

    Returns (allowed, reason) where reason is 'minute' or 'hour'. Cached
    routes bypass this function entirely (see _handle_find_route).
    """
    now = time.time()
    with _cold_search_lock:
        while (_cold_search_minute and
               _cold_search_minute[0] <
               now - APP_COLD_SEARCH_MINUTE_WINDOW_SECONDS):
            _cold_search_minute.popleft()
        if len(_cold_search_minute) >= APP_COLD_SEARCH_MINUTE_MAX:
            return False, 'minute'

        keys = []
        if session_nonce:
            keys.append('sess:' + session_nonce)
        keys.append('ip:' + str(client_ip))
        for key in keys:
            bucket = _cold_search_hour.get(key)
            if not bucket:
                continue
            while (bucket and bucket[0] <
                   now - APP_COLD_SEARCH_HOUR_WINDOW_SECONDS):
                bucket.popleft()
            if len(bucket) >= APP_COLD_SEARCH_HOUR_MAX:
                return False, 'hour'

        _cold_search_minute.append(now)
        for key in keys:
            bucket = _cold_search_hour.get(key)
            if bucket is None:
                bucket = deque()
                _cold_search_hour[key] = bucket
            bucket.append(now)

        if len(_cold_search_hour) > 4096:
            cutoff = now - APP_COLD_SEARCH_HOUR_WINDOW_SECONDS
            for key in [k for k, q in _cold_search_hour.items()
                        if not q or q[-1] < cutoff]:
                _cold_search_hour.pop(key, None)
        return True, ''


# ============================================================
# GTFS update jobs (admin-approved; scheduler + worker threads)
# ============================================================
_gtfs_worker_lock = threading.RLock()
_gtfs_worker_thread = None
_gtfs_scheduler_thread = None
_gtfs_scheduler_stop = threading.Event()


def _gtfs_job_active():
    """True when a GTFS job thread runs or persisted state says so."""
    with _gtfs_worker_lock:
        alive = (_gtfs_worker_thread is not None
                 and _gtfs_worker_thread.is_alive())
    if alive:
        return True
    try:
        return gtfs_update.read_state().get('job', {}).get('state') in (
            'checking', 'updating', 'restarting')
    except Exception:
        return False


def _gtfs_start_job(target, name):
    """Run target() in a daemon thread if no GTFS job is active."""
    global _gtfs_worker_thread
    with _gtfs_worker_lock:
        if ((_gtfs_worker_thread is not None
                and _gtfs_worker_thread.is_alive())
                or _gtfs_job_active()):
            return False
        _gtfs_worker_thread = threading.Thread(
            target=target, daemon=True, name=name)
        _gtfs_worker_thread.start()
        return True


def _gtfs_scheduler_loop():
    """Minute-tick scheduler: twice-daily checks + 03:00 installations.

    - When a check slot (09:00/17:00 Europe/Warsaw) passed since the last
      check → run check, then auto-schedule installation at next 03:00
      when a newer version was found (unless admin cancelled it).
    - When a scheduled installation is due → run the update job.
    - Overdue schedules (e.g. server was down at 03:00) wait for the
      NEXT 03:00 — never install during the day unannounced.
    """
    # Staggered first check after boot: only when overdue (>12h), so a
    # plain restart never pays the ~27MB download immediately.
    try:
        last_at = (gtfs_update.read_state().get('last_check') or {}).get('at')
    except Exception:
        last_at = None
    if not last_at or time.time() - last_at > 12 * 3600:
        if _gtfs_scheduler_stop.wait(60):
            return
        if not _gtfs_job_active():
            try:
                check = gtfs_update.run_check_job()
                gtfs_update.maybe_autoschedule(check)
            except Exception:
                pass
    while not _gtfs_scheduler_stop.is_set():
        if _gtfs_scheduler_stop.wait(60):
            return
        try:
            if _gtfs_job_active():
                continue
            state = gtfs_update.read_state()
            now = time.time()
            sch = state.get('scheduled')
            if sch and now >= sch.get('at', 0):
                _gtfs_start_job(gtfs_update.run_update_job,
                                'gtfs-update-scheduled')
                continue
            last_at = (state.get('last_check') or {}).get('at')
            if gtfs_update.check_due(now, last_at):
                started = _gtfs_start_job(_gtfs_scheduled_check,
                                          'gtfs-check')
                if not started:
                    continue
        except Exception:
            pass


def _gtfs_scheduled_check():
    """Check wrapper for the scheduler: auto-schedules on newer data."""
    try:
        check = gtfs_update.run_check_job()
        gtfs_update.maybe_autoschedule(check)
    except Exception:
        pass


def _start_gtfs_scheduler():
    """Start the twice-daily check thread (VPS-only: admin panel gate)."""
    global _gtfs_scheduler_thread
    if _gtfs_scheduler_thread is not None:
        return
    if not admin_stats.enabled():
        return
    _gtfs_scheduler_stop.clear()
    _gtfs_scheduler_thread = threading.Thread(
        target=_gtfs_scheduler_loop, daemon=True, name='gtfs-scheduler')
    _gtfs_scheduler_thread.start()


# ============================================================
# Map tile proxy (privacy)
# ============================================================
# Leaflet tiles are served from our own origin (/api/tiles/vN/...) so the
# visitor's browser never contacts the tile provider directly — the
# provider never sees the visitor's IP, User-Agent or viewed map area.
# Tiles are cached on disk (processed/tiles/vN/) under a byte budget.
# The version in the URL busts browser caches when cached tiles go bad.
_TILE_RE = re.compile(
    r'^/api/tiles/%s/(\d{1,2})/(\d{1,7})/(\d{1,7})(@2x)?\.png$'
    % re.escape(TILE_CACHE_VERSION))

# Public operational endpoints that stay available even when the public JSON
# API feature is disabled: social cards, map tiles, health/version monitoring
# (autoupdate/README badge), and the password-protected admin panel.
_PUBLIC_API_EXACT = frozenset({
    '/api/og-image', '/api/health', '/api/version', '/api/badge/version',
})
_APP_API_PATHS = frozenset({
    '/api/maintenance', '/api/health', '/api/data-info', '/api/version',
    '/api/pricing', '/api/status', '/api/stops', '/api/stops/search',
    '/api/stop-platforms', '/api/find-route', '/api/cost', '/api/shapes',
    '/api/routes', '/api/stop',
})


def _is_public_api_exception(path):
    return (path in _PUBLIC_API_EXACT
            or path.startswith('/api/tiles/')
            or path.startswith('/api/admin/'))


def _tile_cache_root():
    return os.path.join(data.PROCESSED_DIR, 'tiles')


def _tile_cache_path(z, x, y, retina):
    return os.path.join(
        _tile_cache_root(), TILE_CACHE_VERSION, str(z), str(x),
        f'{y}{retina}.png')


def _remove_legacy_tile_cache():
    """One-time cleanup of pre-versioned cache layouts (e.g. v1 tiles
    watermarked "api key required"). Removes every entry under
    processed/tiles/ except the current version dir."""
    try:
        root = _tile_cache_root()
        for entry in os.listdir(root):
            if entry == TILE_CACHE_VERSION:
                continue
            p = os.path.join(root, entry)
            try:
                if os.path.isdir(p):
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    os.remove(p)
            except OSError:
                continue
    except OSError:
        pass


def _evict_old_tiles(max_bytes):
    """Best-effort LRU eviction of the on-disk tile cache (oldest first)."""
    # Legacy (pre-versioned) layouts are abandoned leftovers — wipe them
    # always, not only when over budget (nothing ever reads them again).
    _remove_legacy_tile_cache()
    try:
        root = os.path.join(_tile_cache_root(), TILE_CACHE_VERSION)
        entries = []
        total = 0
        for dirpath, _dirnames, filenames in os.walk(root):
            for name in filenames:
                if not name.endswith('.png'):
                    continue
                p = os.path.join(dirpath, name)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                entries.append((st.st_mtime, st.st_size, p))
                total += st.st_size
        if total <= max_bytes:
            return
        for _mtime, size, p in sorted(entries):
            try:
                os.remove(p)
            except OSError:
                continue
            total -= size
            if total <= max_bytes:
                break
    except OSError:
        pass


def _fetch_upstream_tile(z, x, y, retina, cache_path):
    """Fetch one tile from the upstream provider, cache it, return bytes."""
    if not TILE_API_KEY:
        # No key → upstream would return "api key required" watermark
        # tiles. Refuse (502) instead of caching garbage.
        get_logger('mpk.http').error(
            'Tile proxy has no TILE_API_KEY configured')
        return None
    upstream = (TILE_UPSTREAM_TEMPLATE.format(z=z, x=x, y=y, r=retina)
                + f'?key={TILE_API_KEY}')
    try:
        req = urllib.request.Request(upstream, headers={
            'User-Agent':
                f'ZaIlePrzejade-tile-proxy/{APP_VERSION} (https://zaileprzeja.de)',
        })
        with urllib.request.urlopen(
                req, timeout=TILE_UPSTREAM_TIMEOUT_SECONDS) as resp:
            if resp.status != 200:
                raise OSError(f'upstream HTTP {resp.status}')
            if 'image' not in (resp.headers.get('Content-Type') or ''):
                raise OSError('upstream response is not an image')
            body = resp.read(1048577)
        if (len(body) > 1048576 or len(body) < 100
                or body[:8] != b'\x89PNG\r\n\x1a\n'):
            raise OSError('upstream returned an invalid tile')
    except Exception:
        get_logger('mpk.http').warning(
            'Tile upstream fetch failed: %s/%s/%s', z, x, y)
        return None
    try:
        os.makedirs(os.path.dirname(cache_path), exist_ok=True)
        tmp = f'{cache_path}.{os.getpid()}.{threading.get_ident()}.tmp'
        with open(tmp, 'wb') as f:
            f.write(body)
        os.replace(tmp, cache_path)
    except OSError:
        get_logger('mpk.http').warning('Tile cache write failed', exc_info=True)
    _evict_old_tiles(TILE_CACHE_MAX_BYTES)
    return body


# ============================================================
# Pre-computed static JSON responses (cached at startup)
# ============================================================
_server_start_time = time.time()
# Route-search requests since server start (display metric; a plain int
# increment is atomic enough under the GIL for this purpose).
_route_requests = 0
_route_timeouts = 0
_route_busy = 0
# panel admina: licznik nieudanych logowań per IP (prosty lockout)
_login_failures = {}
_LOGIN_WINDOW = 600
_LOGIN_MAX = 10

_cached_stops_json = None
_cached_routes_json = None
_cached_stops_json_gz = None
_cached_routes_json_gz = None


def _build_stops_json():
    """Build cached stops JSON response."""
    global _cached_stops_json, _cached_stops_json_gz
    result = []
    for g in data.stops_grouped.values():
        result.append({
            'id': g['id'],
            'name': g['name'],
            'lat': round(g['lat'], 6),
            'lon': round(g['lon'], 6),
            'modes': g['modes'],
            'platform_count': g.get('platform_count', len(g['platforms'])),
        })
    _cached_stops_json = json.dumps(result, ensure_ascii=False).encode('utf-8')
    _cached_stops_json_gz = gzip.compress(_cached_stops_json, compresslevel=6)


def _build_routes_json():
    """Build cached routes JSON response."""
    global _cached_routes_json, _cached_routes_json_gz
    _cached_routes_json = json.dumps(data.routes_list, ensure_ascii=False).encode('utf-8')
    _cached_routes_json_gz = gzip.compress(_cached_routes_json, compresslevel=6)


def html_escape(s):
    """Escape a string for safe insertion into HTML."""
    return html.escape(str(s), quote=True)


# ============================================================
# HTTP Request Handler
# ============================================================

_OG_META_RE = re.compile(
    r'<meta\s+(property|name)="(og:image:type|og:image:alt|og:image|'
    r'og:title|og:description|og:url|twitter:image:alt|twitter:image|'
    r'twitter:title|twitter:description)"\s+content="[^"]*"\s*/?>')


_GTFS_PLACEHOLDER_RE = re.compile(r'\{\{GTFS_(VERSION|DATES)\}\}')


def _render_md_placeholders(text):
    """Substitute GTFS placeholders in public markdown texts.

    {{GTFS_VERSION}} → feed version from metadata.json,
    {{GTFS_DATES}} → validity range as DD.MM.RRRR–DD.MM.RRRR.
    Keeps displayed data-access dates in sync with regenerations
    without repo churn (substitution happens on every serve).
    """
    meta = data.feed_metadata or {}

    def _fmt(d):
        d = str(d or '')
        if len(d) == 8 and d.isdigit():
            return f'{d[6:8]}.{d[4:6]}.{d[0:4]}'
        return '—'

    values = {
        'VERSION': str(meta.get('version') or '—'),
        'DATES': f"{_fmt(meta.get('start_date'))}–{_fmt(meta.get('end_date'))}",
    }
    return _GTFS_PLACEHOLDER_RE.sub(lambda m: values[m.group(1)], text)


def _rewrite_og_meta(page_html, values):
    """Rewrite OG/Twitter meta tag contents by key.

    Regex-based (not exact-string replace), so editing the default texts
    in index.html cannot silently break crawler rewriting.
    """
    def _sub(m):
        attr, key = m.group(1), m.group(2)
        value = values.get(key)
        if value is None:
            return m.group(0)
        return f'<meta {attr}="{key}" content="{value}">'
    return _OG_META_RE.sub(_sub, page_html)



# ============================================================
# Indexable content pages (SEO)
# ============================================================
# The same markdown files as the modals (info/warning/privacy/author)
# plus FAQ rendered server-side to real HTML, so crawlers and AI agents
# can read the content without executing JS.
_CONTENT_PAGES = {
    '/o-taryfie': {
        'file': 'info.md',
        'title': 'Taryfa odległościowa w Krakowie: cennik i zasady',
        'description': 'Taryfa odległościowa w Krakowie: cennik 4 zł / 2 zł do 3,5 km, +0,50 zł za 500 m, limit 20 zł na dobę. Planowany start 1 kwietnia 2027 r. Sprawdź zasady i najważniejsze daty.',
        'heading': 'O taryfie odległościowej',
    },
    '/faq': {
        'file': 'faq.md',
        'title': 'Najczęstsze pytania o taryfę odległościową w Krakowie',
        'description': 'Najczęstsze pytania o taryfę odległościową w Krakowie: start, cennik, odległość A→B, przesiadki, aplikacje mobilne i bilety czasowe.',
        'heading': 'Najczęściej zadawane pytania',
    },
    '/autor': {
        'file': 'author.md',
        'title': 'O autorze',
        'description': 'O projekcie Za Ile Przejadę?: niezależny kalkulator taryfy odległościowej w Krakowie oparty na danych GTFS ZTP.',
        'heading': 'O autorze',
    },
    '/prywatnosc': {
        'file': 'privacy.md',
        'title': 'Prywatność',
        'description': 'Zasady prywatności kalkulatora Za Ile Przejadę?: bez kont, reklam i analityki. Statystyki liczymy na solonym skrócie adresu IP, a mapę serwujemy z własnego serwera.',
        'heading': 'Prywatność',
    },
}


def _md_inline(text):
    """Escape and apply the inline markdown subset used by public/*.md."""
    text = html.escape(text)
    text = re.sub(r'\[([^\]]+)\]\(([^)]+)\)',
                  r'<a href="\2" rel="noopener">\1</a>', text)
    text = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', text)
    text = re.sub(r'(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)', r'<em>\1</em>', text)
    return text


def _markdown_to_html(md_text):
    """Minimal renderer for the app's own content markdown (headings,
    lists, bold/italic, links, quotes, rules). Keeps the markdown files
    as the single source for modals and the indexable HTML pages."""
    out = []
    in_list = False
    for raw_line in md_text.splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()
        if stripped.startswith('- '):
            if not in_list:
                out.append('<ul>')
                in_list = True
            out.append('<li>' + _md_inline(stripped[2:]) + '</li>')
            continue
        if in_list:
            out.append('</ul>')
            in_list = False
        if not stripped:
            continue
        if stripped.startswith('### '):
            out.append('<h3>' + _md_inline(stripped[4:]) + '</h3>')
        elif stripped.startswith('## '):
            out.append('<h2>' + _md_inline(stripped[3:]) + '</h2>')
        elif stripped.startswith('# '):
            out.append('<h1>' + _md_inline(stripped[2:]) + '</h1>')
        elif stripped == '---':
            out.append('<hr>')
        elif stripped.startswith('> '):
            out.append('<blockquote>' + _md_inline(stripped[2:]) + '</blockquote>')
        else:
            out.append('<p>' + _md_inline(stripped) + '</p>')
    if in_list:
        out.append('</ul>')
    return '\n'.join(out)


def _md_plain(text):
    """Plain text from markdown for JSON-LD answer strings."""
    text = re.sub(r'\[([^\]]+)\]\(([^)]+)\)', r'\1', text)
    return text.replace('**', '').replace('*', '').strip()


def _faq_json_ld(md_text):
    """FAQPage JSON-LD from a markdown file: '## Question' + answer lines."""
    items = []
    question = None
    answer_lines = []
    for raw_line in md_text.splitlines():
        line = raw_line.strip()
        if line.startswith('## '):
            if question and answer_lines:
                items.append((question, ' '.join(answer_lines)))
            question = _md_plain(line[3:])
            answer_lines = []
        elif question is not None and line and not line.startswith('# '):
            answer_lines.append(_md_plain(line))
    if question and answer_lines:
        items.append((question, ' '.join(answer_lines)))
    if not items:
        return ''
    data_obj = {
        '@context': 'https://schema.org',
        '@type': 'FAQPage',
        'mainEntity': [
            {'@type': 'Question', 'name': q,
             'acceptedAnswer': {'@type': 'Answer', 'text': a}}
            for q, a in items
        ],
    }
    return json.dumps(data_obj, ensure_ascii=False).replace('</', '<\\/')


def _render_content_page(page_path, md_text):
    spec = _CONTENT_PAGES[page_path]
    canonical = PUBLIC_BASE_URL + page_path
    title_full = spec['title'] + ' | Za Ile Przejadę?'
    body_html = _markdown_to_html(md_text)
    json_ld = ''
    if page_path == '/faq':
        faq = _faq_json_ld(md_text)
        if faq:
            json_ld = f'    <script type="application/ld+json">{faq}</script>\n'
    nav_parts = []
    for p, label in (('/o-taryfie', 'O taryfie'), ('/faq', 'FAQ'),
                     ('/prywatnosc', 'Prywatność'), ('/autor', 'Autor')):
        cur = ' aria-current="page"' if p == page_path else ''
        nav_parts.append(f'<a href="{p}"{cur}>{label}</a>')
    nav = ''.join(nav_parts)
    return f'''<!DOCTYPE html>
<html lang="pl">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{html.escape(title_full)}</title>
    <meta name="description" content="{html.escape(spec['description'])}">
    <link rel="canonical" href="{html.escape(canonical)}">
    <meta property="og:title" content="{html.escape(title_full)}">
    <meta property="og:description" content="{html.escape(spec['description'])}">
    <meta property="og:type" content="article">
    <meta property="og:url" content="{html.escape(canonical)}">
    <meta property="og:image" content="{html.escape(PUBLIC_BASE_URL)}/og-image.png?v={APP_VERSION}">
    <meta property="og:site_name" content="Za Ile Przejadę?">
    <meta name="theme-color" content="#1a5276">
    <link rel="icon" type="image/svg+xml" href="/favicon.svg">
    <link rel="stylesheet" href="/pages.min.css?v={APP_VERSION}">
{json_ld}</head>
<body class="content-page">
    <header class="site-header">
        <a class="brand" href="/"><img src="/logo.svg" alt="" width="36" height="36"><span>Za Ile Przejadę?</span></a>
        <nav class="site-nav" aria-label="Nawigacja">{nav}</nav>
    </header>
    <main class="content">
        <article class="prose">
{body_html}
        </article>
        <p class="back-link"><a href="/">← Wróć do kalkulatora</a></p>
    </main>
    <footer class="site-footer">
        <span>Niezależny kalkulator. Nie jest oficjalnym narzędziem ZTP, MPK ani mKraków.</span>
    </footer>
</body>
</html>
'''


class MPKRequestHandler(SimpleHTTPRequestHandler):
    """Custom request handler for MPK Kraków app."""

    server_version = ''
    sys_version = ''
    # HTTP/1.1 lets Cloudflare reuse the origin connection instead of a new
    # TCP/thread per request. timeout closes idle keep-alive sockets.
    protocol_version = 'HTTP/1.1'
    timeout = 15
    # Small responses (health, version) otherwise sit in Nagle/delayed-ACK
    # for ~40 ms on a persistent connection.
    disable_nagle_algorithm = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=PUBLIC_DIR, **kwargs)

    def _close_on_body(self):
        """A GET/HEAD/OPTIONS body is never consumed; close instead of
        letting unread bytes become the next request on a keep-alive socket."""
        length = (self.headers.get('Content-Length') or '').strip()
        if self.headers.get('Transfer-Encoding') or (length and length != '0'):
            self.close_connection = True

    def do_HEAD(self):
        self._close_on_body()
        self._head_only = True
        self.do_GET()

    def do_POST(self):
        # Admin handlers cap how much of the body they read. Close the
        # connection so unread bytes cannot become the next request.
        self.close_connection = True
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path in ('/api/admin/login', '/api/admin/logout',
                           '/api/admin/gtfs-check', '/api/admin/gtfs-cancel',
                           '/api/admin/gtfs-update', '/api/admin/operator'):
            self.handle_api(parsed.path, {})
            return
        self.send_error_page(405)

    def do_PUT(self):
        self.close_connection = True
        self.send_error_page(405)

    def do_DELETE(self):
        self.close_connection = True
        self.send_error_page(405)

    def do_PATCH(self):
        self.close_connection = True
        self.send_error_page(405)

    def do_OPTIONS(self):
        self._close_on_body()
        self.send_response(204)
        self.send_header('Allow', 'GET, HEAD, OPTIONS')
        self.end_headers()

    def _send_body(self, body):
        """Write the response body, unless this is a HEAD request."""
        if not getattr(self, '_head_only', False):
            self.wfile.write(body)

    def _send_rate_limited(self, retry_after='3'):
        self.send_response(429)
        self.send_header('Retry-After', str(retry_after))
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        body = '{"error":"Zbyt wiele zapytan. Sprobuj ponownie za chwile."}'.encode()
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self._send_body(body)

    def do_GET(self):
        self._close_on_body()
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        if path.startswith('/_app/'):
            self.handle_app_api(path, query)
            return

        if path.startswith('/api/'):
            self.handle_api(path, query)
            return

        # Rate limit static file requests
        client_ip = _get_client_ip(self)
        if not _rate_limit_ok(client_ip):
            self.send_error_page(429)
            return

        if path in BLOCKED_PATHS or any(path.startswith(p) for p in BLOCKED_PREFIXES):
            self.send_error_page(404)
            return

        # Indexable content pages (SEO): markdown rendered to real HTML.
        content_path = path.rstrip('/') or '/'
        if content_path in _CONTENT_PAGES:
            self._serve_content_page(content_path)
            return

        # Panel admina: istnieje tylko gdy na tej maszynie ustawiono hasło
        if path == '/panel':
            if not admin_stats.enabled():
                self.send_error_page(404)
                return
            # Panel to zamknięty dokument (inline <style>/<script>, zero
            # treści użytkowników) — per-response CSP: skrypt pod nonce,
            # style inline dozwolone tylko dla TEJ strony.
            nonce = generate_nonce()
            body = PANEL_PAGE.replace('__CSP_NONCE__', nonce).encode('utf-8')
            self._csp_policy = (
                "default-src 'self'; "
                f"script-src 'self' 'nonce-{nonce}'; "
                "style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data:; connect-src 'self'; "
                "frame-ancestors 'none'; base-uri 'none'; "
                "form-action 'self'"
            )
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Robots-Tag', 'noindex, nofollow')
            self.send_header('Set-Cookie', _app_session_cookie_header(self))
            self.end_headers()
            self._send_body(body)
            return

        if path == '/':
            # Operator traffic is RECORDED but flagged (op=1) — the panel
            # hides it by default with a toggle to reveal. Rate limiting
            # below still applies to everyone.
            op = 1 if _is_operator(self) else 0
            bot = _classify_bot(self.headers.get('User-Agent', ''))
            admin_stats.record_visit(_get_client_ip(self), op=op, bot=bot)

        # Serve favicon.svg
        if path == '/favicon.svg':
            favicon_path = os.path.join(PUBLIC_DIR, 'favicon.svg')
            if os.path.isfile(favicon_path):
                with open(favicon_path, 'r', encoding='utf-8') as f:
                    body = f.read().encode('utf-8')
            else:
                body = data.logo_svg_content.encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'image/svg+xml')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', f'public, max-age={FAVICON_CACHE_MAX_AGE}')
            self.end_headers()
            self._send_body(body)
            return

        if path == '/' or path == '':
            path = '/index.html'

        file_path = os.path.realpath(os.path.normpath(
            os.path.join(PUBLIC_DIR, path.lstrip('/'))))
        if os.path.commonpath([PUBLIC_DIR, file_path]) != PUBLIC_DIR:
            self.send_error_page(403)
            return

        if not os.path.isfile(file_path):
            self.send_error_page(404)
            return

        # Crawler detection for OG meta rewriting
        user_agent = self.headers.get('User-Agent', '').lower()
        is_crawler = any(bot in user_agent for bot in _BOT_LIST)

        from_stop = query.get('from', [''])[0]
        to_stop = query.get('to', [''])[0]
        mode = query.get('mode', ['short'])[0]

        if is_crawler and from_stop and to_stop and path in ('/', '', '/index.html'):
            self.serve_modified_html(from_stop, to_stop, mode)
            return

        # Static assets: serve directly with long-lived caching. Versioned
        # URLs (?v=...) are immutable (cache for a year); unversioned assets
        # get 1 hour — enough to cut repeat page-load traffic.
        if path.endswith(('.js', '.css', '.svg', '.png', '.ico', '.webmanifest')):
            try:
                with open(file_path, 'rb') as f:
                    body = f.read()
            except OSError:
                self.send_error_page(404)
                return
            self.send_response(200)
            self.send_header('Content-Type', self.guess_type(file_path))
            self.send_header('Content-Length', str(len(body)))
            if 'v' in query:
                self.send_header(
                    'Cache-Control',
                    f'public, max-age={STATIC_CACHE_MAX_AGE_VERSIONED}, immutable')
            else:
                self.send_header(
                    'Cache-Control',
                    f'public, max-age={STATIC_CACHE_MAX_AGE_UNVERSIONED}')
            self.end_headers()
            self._send_body(body)
            return

        # Serve index.html with CSP nonce injection.
        # Generic: every external <script> gets the nonce, so bumping asset
        # versions or adding scripts in index.html cannot silently break CSP.
        if path == '/index.html':
            try:
                with open(file_path, 'r', encoding='utf-8') as f:
                    page_html = f.read()
                # Generate the nonce up front — _security_headers() reuses it
                # when the headers are actually sent below.
                nonce = getattr(self, '_csp_nonce', None) or generate_nonce()
                self._csp_nonce = nonce

                def _add_nonce(m):
                    attrs = m.group(1)
                    if 'nonce=' in attrs or 'application/ld+json' in attrs:
                        return m.group(0)
                    return f'<script{attrs} nonce="{nonce}">'

                page_html = re.sub(r'<script\b([^>]*)>', _add_nonce, page_html)
                page_html = page_html.replace('?v=__VERSION__', f'?v={APP_VERSION}')
                body = page_html.encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
                self.send_header('Set-Cookie', _app_session_cookie_header(self))
                self.end_headers()
                self._send_body(body)
                return
            except Exception:
                get_logger('mpk.http').warning('Failed to serve index.html with nonce injection', exc_info=True)
                pass  # Fall through to default handler

        # Markdown texts (info/warning/author/privacy modals): substitute
        # GTFS placeholders with the current feed metadata, so displayed
        # data-access dates stay in sync with regenerations. Never cached.
        if path.endswith('.md'):
            try:
                with open(file_path, 'r', encoding='utf-8') as f:
                    md_text = f.read()
                body = _render_md_placeholders(md_text).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'text/markdown; charset=utf-8')
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
                self.end_headers()
                self._send_body(body)
                return
            except OSError:
                self.send_error_page(404)
                return

        super().do_GET()

    def _serve_content_page(self, page_path):
        spec = _CONTENT_PAGES[page_path]
        file_path = os.path.join(PUBLIC_DIR, spec['file'])
        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                md_text = _render_md_placeholders(f.read())
        except OSError:
            self.send_error_page(404)
            return
        body = _render_content_page(page_path, md_text).encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'public, max-age=300')
        self.end_headers()
        self._send_body(body)

    def serve_modified_html(self, from_stop, to_stop, mode):
        """Serve HTML with modified OG tags for crawlers."""
        try:
            file_path = os.path.join(PUBLIC_DIR, 'index.html')
            with open(file_path, 'r', encoding='utf-8') as f:
                page_html = f.read()

            if mode not in ('short', 'convenient', 'cheap'):
                mode = 'short'

            from_name = "Przystanek początkowy"
            to_name = "Przystanek końcowy"

            from_group = data.stops_grouped.get(from_stop)
            to_group = data.stops_grouped.get(to_stop)

            if from_group:
                from_name = from_group['name']
            if to_group:
                to_name = to_group['name']

            # Use proper URL encoding for query parameters
            from_stop_url = urllib.parse.quote(from_stop, safe='')
            to_stop_url = urllib.parse.quote(to_stop, safe='')
            mode_url = urllib.parse.quote(mode, safe='')

            og_image_url = (
                f"{PUBLIC_BASE_URL}/api/og-image?from={from_stop_url}"
                f"&to={to_stop_url}&mode={mode_url}&v={APP_VERSION}")
            current_url = f"{PUBLIC_BASE_URL}/?from={from_stop_url}&to={to_stop_url}&mode={mode_url}"
            title = f"Za Ile Przejadę? {from_name} → {to_name}"
            description = (
                f"Oblicz koszt przejazdu z przystanku {from_name} "
                f"do przystanku {to_name} w nowym systemie biletów "
                f"komunikacji miejskiej w Krakowie.")
            cache_mode = mode if mode in ('cheap', 'convenient') else 'cheap'
            result, _err = pathfinding.get_cached_route_result(
                from_stop, to_stop, cache_mode)
            if result:
                description += (
                    f" Szacunkowa cena: "
                    f"{_format_normal_fare(result['cost_regular'])} "
                    f"(normalny).")
            alt = f"Podgląd trasy: {from_name} → {to_name}"

            page_html = _rewrite_og_meta(page_html, {
                'og:title': html_escape(title),
                'og:description': html_escape(description),
                'og:url': html_escape(current_url),
                'og:image': html_escape(og_image_url),
                'og:image:type': 'image/png',
                'og:image:alt': html_escape(alt),
                'twitter:title': html_escape(title),
                'twitter:description': html_escape(description),
                'twitter:image': html_escape(og_image_url),
                'twitter:image:alt': html_escape(alt),
            })

            page_html = page_html.replace('?v=__VERSION__', f'?v={APP_VERSION}')
            body = page_html.encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
            self.end_headers()
            self._send_body(body)

        except Exception:
            super().do_GET()

    # ------------------------------------------------------------
    # Admin panel (VPS-only, password-gated)
    # ------------------------------------------------------------
    def _admin_session_token(self):
        """Extract admin_session cookie value, or None."""
        cookies = self.headers.get('Cookie', '')
        for part in cookies.split(';'):
            if '=' in part:
                k, v = part.split('=', 1)
                if k.strip() == 'admin_session':
                    return v.strip()
        return None

    def _admin_401(self):
        body = '{"error":"unauthorized"}'.encode()
        self.send_response(401)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self._send_body(body)

    def _handle_admin_api(self, path, query):
        if path == '/api/admin/session':
            if admin_stats.session_ok(self._admin_session_token()):
                self.serve_json({'ok': True})
            else:
                self.send_error_page(401)
            return

        if path == '/api/admin/login':
            # POST with JSON body {"password": "..."}
            try:
                length = int(self.headers.get('Content-Length', '0') or 0)
                payload = json.loads(
                    self.rfile.read(min(length, 4096)) or b'{}')
            except Exception:
                payload = {}
            password = str(payload.get('password', ''))
            client_ip = _get_client_ip(self)

            # simple per-IP lockout against password guessing
            now = time.monotonic()
            start, count = _login_failures.get(client_ip, (0, 0))
            if now - start < _LOGIN_WINDOW and count >= _LOGIN_MAX:
                self.send_error_page(429)
                return
            if not admin_stats.verify_password(password):
                # constant-ish cost + delay against brute force
                time.sleep(0.6)
                if now - start >= _LOGIN_WINDOW:
                    _login_failures[client_ip] = (now, 1)
                else:
                    _login_failures[client_ip] = (start, count + 1)
                self.send_error_page(401)
                return

            _login_failures.pop(client_ip, None)
            token = admin_stats.create_session()
            host = (self.headers.get('Host') or '').split(':')[0]
            cookie = (f'admin_session={token}; Path=/; HttpOnly; '
                      f'SameSite=Strict; Max-Age={admin_stats.SESSION_TTL}')
            if not (host.startswith('localhost') or host.startswith('127.')):
                cookie += '; Secure'
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Set-Cookie', cookie)
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            return

        # poniżej: wymagana sesja
        if not admin_stats.session_ok(self._admin_session_token()):
            self.send_error_page(401)
            return

        if path == '/api/admin/stats':
            # opcjonalny zakres dat (YYYY-MM-DD, Europe/Warsaw); bez niego
            # — ostatnie 30 dni. Historia sięga wstecz co najwyżej do okna
            # retencji (domyślnie 90 dni, potem zdarzenia są usuwane).
            # op=1 dokleja ruch operatora (domyślnie ukryty).
            f_str = (query.get('from', [''])[0] or '')[:10]
            t_str = (query.get('to', [''])[0] or '')[:10]
            include_op = (query.get('op', [''])[0] or '') == '1'
            try:
                from_ts, to_ts = admin_stats.parse_warsaw_range(f_str, t_str)
                f_str, t_str = min(f_str, t_str), max(f_str, t_str)
            except ValueError:
                # domyślnie: ostatnie 30 dni (etykieta + zakres dla tabel)
                from datetime import datetime as _dt, timedelta as _td
                from .admin_stats import WARSAW as _W
                t_str = _dt.now(_W).strftime('%Y-%m-%d')
                f_str = (_dt.now(_W) - _td(days=29)).strftime('%Y-%m-%d')
                from_ts = to_ts = None
            daily, unique_total, stats_meta = admin_stats.daily_series(
                from_ts=from_ts, to_ts=to_ts, include_op=include_op)
            searches = admin_stats.recent_searches(
                limit=100, from_ts=from_ts, to_ts=to_ts,
                include_op=include_op)
            for s in searches:
                d = s.get('detail') or {}
                for key in ('from', 'to'):
                    gid = d.get(key)
                    grp = data.stops_grouped.get(gid) if gid else None
                    d[key + '_name'] = grp['name'] if grp else None
            top_pairs = admin_stats.top_pairs(limit=10)
            for p in top_pairs:
                fg = data.stops_grouped.get(p['from'])
                tg = data.stops_grouped.get(p['to'])
                p['from_name'] = fg['name'] if fg else p['from']
                p['to_name'] = tg['name'] if tg else p['to']
            top_stops = admin_stats.top_stops(limit=10)
            for st in top_stops:
                grp = data.stops_grouped.get(st['id'])
                st['name'] = grp['name'] if grp else st['id']
            self.serve_json({
                'daily': daily,
                'unique_total': len(unique_total),
                'unique_exact': stats_meta['unique_exact'],
                'unique_since': stats_meta['unique_since'],
                'bots_since': stats_meta.get('bots_since'),
                'op_included': include_op,
                'op_hidden': stats_meta.get('op_hidden', {'requests': 0,
                                                          'visits': 0}),
                'searches': searches,
                'top_pairs': top_pairs,
                'top_stops': top_stops,
                'range': {'from': f_str, 'to': t_str},
                'restarts': admin_stats.restarts(from_ts=from_ts,
                                                 to_ts=to_ts),
                'updates': admin_stats.read_updates(from_str=f_str,
                                                    to_str=t_str),
            })
            return

        if path == '/api/admin/logout':
            admin_stats.drop_session(self._admin_session_token())
            self.serve_json({'ok': True})
            return

        if path == '/api/admin/gtfs-status':
            state = gtfs_update.read_state()
            self.serve_json({
                'current': {
                    'version': data.feed_metadata.get('version', ''),
                    'start_date': data.feed_metadata.get('start_date', ''),
                    'end_date': data.feed_metadata.get('end_date', ''),
                },
                'last_check': state.get('last_check'),
                'last_done': state.get('last_done'),
                'scheduled': state.get('scheduled'),
                'job': state.get('job'),
                'migration_pending': _GTFS_OUTPUTS_TRACKED,
            })
            return

        if path == '/api/admin/gtfs-check':
            # Manual freshness check (same as scheduled: newer data gets
            # auto-scheduled for 03:00).
            if not _gtfs_start_job(_gtfs_scheduled_check, 'gtfs-check'):
                self.serve_json(
                    {'error': 'Sprawdzanie już trwa. Spróbuj za chwilę.'},
                    status=409)
                return
            self.serve_json({'started': True}, status=202)
            return

        if path == '/api/admin/gtfs-cancel':
            # Cancel a scheduled installation (safe: no side effects).
            # The same version will not be auto-scheduled again.
            if gtfs_update.cancel_scheduled():
                self.serve_json({'cancelled': True})
            else:
                self.serve_json({'cancelled': False,
                                 'error': 'Brak zaplanowanej instalacji.'})
            return

        if path == '/api/admin/operator':
            # Operator's own device: status + opt-in exclusion from stats.
            # GET → {excluded, via_session, via_cookie}; POST {excluded}
            # sets/clears the `operator=1` cookie (session-gated, so only
            # the admin can arm it — and only ever for their own browser).
            cookies = _request_cookies(self)
            via_cookie = cookies.get('operator') == '1'
            via_session = admin_stats.session_ok(
                cookies.get('admin_session'))
            if self.command == 'POST':
                try:
                    length = int(self.headers.get('Content-Length', '0') or 0)
                    payload = json.loads(
                        self.rfile.read(min(length, 4096)) or b'{}')
                except Exception:
                    payload = {}
                want = bool(payload.get('excluded'))
                host = (self.headers.get('Host') or '').split(':')[0]
                if want:
                    cookie = ('operator=1; Path=/; Max-Age=315360000; '
                              'SameSite=Lax; HttpOnly')
                    if not (host.startswith('localhost')
                            or host.startswith('127.')):
                        cookie += '; Secure'
                else:
                    cookie = ('operator=; Path=/; Max-Age=0; '
                              'SameSite=Lax; HttpOnly')
                self.send_response(200)
                self.send_header('Content-Type',
                                 'application/json; charset=utf-8')
                self.send_header('Set-Cookie', cookie)
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                body = json.dumps(
                    {'excluded': want or via_session,
                     'via_session': via_session,
                     'via_cookie': want},
                    ensure_ascii=False).encode('utf-8')
                self._send_body(body)
                return
            self.serve_json({
                'excluded': via_cookie or via_session,
                'via_session': via_session,
                'via_cookie': via_cookie,
            })
            return

        if path == '/api/admin/gtfs-update':
            try:
                length = int(self.headers.get('Content-Length', '0') or 0)
                payload = json.loads(
                    self.rfile.read(min(length, 4096)) or b'{}')
            except Exception:
                payload = {}
            if not payload.get('confirm'):
                self.serve_json(
                    {'error': 'Brak potwierdzenia (confirm:true).'},
                    status=400)
                return
            if _GTFS_OUTPUTS_TRACKED:
                # Regenerated data would be wiped by autoupdate's reset.
                self.serve_json(
                    {'error': 'Dokończ migrację danych (faza 2: git rm).'},
                    status=409)
                return
            state = gtfs_update.read_state()
            if not (state.get('last_check') or {}).get('newer') \
                    and not state.get('scheduled'):
                # The newer flag is relative ("changed since last check")
                # and a later check may have flipped it while a scheduled
                # install was still pending — a pending schedule counts too.
                self.serve_json(
                    {'error': 'Brak potwierdzonej nowszej wersji danych.'},
                    status=400)
                return
            if not _gtfs_start_job(gtfs_update.run_update_job, 'gtfs-update'):
                self.serve_json(
                    {'error': 'Aktualizacja już trwa. Spróbuj za chwilę.'},
                    status=409)
                return
            self.serve_json({'started': True}, status=202)
            return

        self.send_error_page(404)

    # ------------------------------------------------------------
    # API routing
    # ------------------------------------------------------------
    def handle_app_api(self, path, query):
        """Internal app API (/_app/*). Requires the signed zip_session cookie."""
        suffix = path[len('/_app/'):] if path.startswith('/_app/') else ''
        internal_path = '/api/' + suffix
        if internal_path not in _APP_API_PATHS:
            self.send_error_page(404)
            return
        nonce = _app_session_nonce(self)
        if not nonce:
            self.serve_json({'error': 'Session required'}, status=401)
            return
        self._app_session_nonce = nonce
        self._app_internal = True
        if internal_path == '/api/find-route':
            client_ip = _get_client_ip(self)
            if not _rate_limit_ok(
                    'app-sess:' + nonce, expensive=True,
                    limit=APP_FIND_RATE_LIMIT_MAX,
                    window=APP_FIND_RATE_LIMIT_WINDOW_SECONDS):
                self._send_rate_limited('3')
                return
            if not _rate_limit_ok(
                    'app-ip:' + client_ip, expensive=True,
                    limit=APP_FIND_RATE_LIMIT_MAX,
                    window=APP_FIND_RATE_LIMIT_WINDOW_SECONDS):
                self._send_rate_limited('3')
                return
        self.handle_api(internal_path, query, internal=True)

    def handle_api(self, path, query, internal=False):
        """Handle API requests (public /api/* feature or internal /_app/*)."""
        try:
            if (not internal and not PUBLIC_API_ENABLED
                    and not _is_public_api_exception(path)):
                self.send_error_page(404)
                return
            # --- Panel admina (VPS-only; bez pliku hasła: 404) ---
            if path.startswith('/api/admin/'):
                if not admin_stats.enabled():
                    self.send_error_page(404)
                    return
                self._handle_admin_api(path, query)
                return
            # Only truly expensive endpoints (route search, OG image) are
            # rate-limited. Cheap pre-computed/lookup endpoints must never
            # 429 a page load — a burst on a shared IP would blank the map.
            expensive = path in ('/api/find-route', '/api/og-image',
                                 '/api/admin/login')
            if not internal and expensive:
                client_ip = _get_client_ip(self)
                if not _rate_limit_ok(client_ip, expensive=True):
                    self._send_rate_limited('3')
                    return

            if path == '/api/stops':
                self.serve_json_cached(path)

            elif path == '/api/stops/search':
                self._handle_stops_search(query)

            elif path == '/api/stop-platforms':
                self._handle_stop_platforms(query)

            elif path == '/api/find-route':
                self._handle_find_route(query)

            elif path == '/api/cost':
                self._handle_cost(query)

            elif path == '/api/pricing':
                self.serve_json({
                    'base_distance_km': cost.BASE_DISTANCE,
                    'base_cost_regular': cost.BASE_COST_REGULAR,
                    'base_cost_reduced': cost.BASE_COST_REDUCED,
                    'segment_distance_km': cost.SEGMENT_DISTANCE,
                    'segment_cost_regular': cost.SEGMENT_COST_REGULAR,
                    'segment_cost_reduced': cost.SEGMENT_COST_REDUCED,
                    'max_cost_regular': cost.MAX_COST_REGULAR,
                    'max_cost_reduced': cost.MAX_COST_REDUCED,
                    'max_daily_cost_regular': cost.MAX_DAILY_COST_REGULAR,
                    'max_daily_cost_reduced': cost.MAX_DAILY_COST_REDUCED,
                    'distance_rule': 'straight_line_per_ride',
                    'transfer_rule': 'each_vehicle_separate_initial',
                })

            elif path == '/api/shapes':
                self._handle_shapes(query)

            elif path == '/api/health':
                # Verify data integrity
                if not data.stops_grouped or not data.adjacency:
                    self.serve_json({'status': 'degraded', 'error': 'Data not loaded'}, status=503)
                    return
                self.serve_json({'status': 'ok'})

            elif path == '/api/status':
                self._handle_status()

            elif path == '/api/version':
                self.serve_json({'version': APP_VERSION})

            elif path == '/api/maintenance':
                # Public, cheap, never rate-limited: drives the frontend
                # maintenance banner + blocks searches during GTFS updates.
                try:
                    job = gtfs_update.read_state().get('job') or {}
                except Exception:
                    job = {}
                active = job.get('state') == 'updating'
                self.serve_json({
                    'active': active,
                    'progress': job.get('progress', 0) if active else 0,
                    'phase': job.get('phase', '') if active else '',
                })

            elif path == '/api/badge/version':
                # shields.io endpoint badge: zawsze wersja URUCHOMIONEGO
                # serwera, bez ręcznych podbijać w README
                self.serve_json({
                    'schemaVersion': 1,
                    'label': 'wersja',
                    'message': APP_VERSION,
                    'color': '2A5BD5',
                    'cacheSeconds': 900,
                })

            elif path == '/api/data-info':
                meta = data.feed_metadata
                self.serve_json({
                    'version': meta.get('version', ''),
                    'start_date': meta.get('start_date', ''),
                    'end_date': meta.get('end_date', ''),
                    'publisher': meta.get('publisher', ''),
                    'url': meta.get('url', ''),
                })

            elif path == '/api/routes':
                self.serve_json_cached(path)

            elif path.startswith('/api/tiles/'):
                self._handle_tiles(path)

            elif path == '/api/stop':
                self._handle_stop_info(query)

            elif path == '/api/og-image':
                self._handle_og_image(query)

            else:
                self.serve_json({'error': 'Unknown API endpoint'}, status=404)

        except Exception:
            traceback.print_exc(file=sys.stderr)
            # If a response already went out (partially), starting another
            # one would only raise again — give up quietly.
            if getattr(self, '_headers_sent', False):
                return
            try:
                # Suppress the default HTML error page so the response stays JSON
                self.send_response(500)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(b'{"error": "Internal server error"}')))
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                self._send_body(b'{"error": "Internal server error"}')
            except OSError:
                pass

    # ------------------------------------------------------------
    # Individual API handlers
    # ------------------------------------------------------------
    def _handle_stops_search(self, query):
        q = query.get('q', [''])[0].lower().strip()
        if len(q) > SEARCH_MAX_QUERY_LENGTH:
            q = q[:SEARCH_MAX_QUERY_LENGTH]
        if len(q) < SEARCH_MIN_QUERY_LENGTH:
            self.serve_json([])
            return
        results = []
        seen = set()
        # Prefix-based search (fast)
        for prefix_len in range(min(SEARCH_PREFIX_MAX_LENGTH, len(q)), 1, -1):
            prefix = q[:prefix_len]
            if prefix in data.stop_search_index:
                for name_lower, group_id in data.stop_search_index[prefix]:
                    if group_id not in seen and q in name_lower:
                        seen.add(group_id)
                        g = data.stops_grouped[group_id]
                        results.append({
                            'id': g['id'],
                            'name': g['name'],
                            'lat': round(g['lat'], 6),
                            'lon': round(g['lon'], 6),
                            'modes': g['modes'],
                            'platform_count': g.get('platform_count', len(g['platforms'])),
                        })
                if results:
                    break
        # Fallback: full scan (for queries that don't match any prefix)
        if not results:
            for name_lower, group_ids in data.stops_by_name_grouped.items():
                if q in name_lower:
                    for group_id in group_ids:
                        if group_id not in seen:
                            seen.add(group_id)
                            g = data.stops_grouped[group_id]
                            results.append({
                                'id': g['id'],
                                'name': g['name'],
                                'lat': round(g['lat'], 6),
                                'lon': round(g['lon'], 6),
                                'modes': g['modes'],
                                'platform_count': g.get('platform_count', len(g['platforms'])),
                            })
        self.serve_json(results[:SEARCH_MAX_RESULTS])

    def _handle_stop_platforms(self, query):
        group_id = query.get('id', [''])[0]
        valid, error = validate_group_id(group_id)
        if not valid:
            self.serve_json({'error': error}, status=400)
            return
        group = data.stops_grouped.get(group_id)
        if group:
            self.serve_json({
                'id': group['id'],
                'name': group['name'],
                'lat': round(group['lat'], 6),
                'lon': round(group['lon'], 6),
                'modes': group['modes'],
                'platforms': group['platforms'],
            })
        else:
            self.serve_json({'error': 'Stop group not found'}, status=404)

    def _handle_find_route(self, query):
        from_stop = query.get('from', [''])[0]
        to_stop = query.get('to', [''])[0]

        valid, error = validate_group_id(from_stop)
        if not valid:
            self.serve_json({'error': error}, status=400)
            return
        valid, error = validate_group_id(to_stop)
        if not valid:
            self.serve_json({'error': error}, status=400)
            return

        if from_stop not in data.stops_grouped:
            self.serve_json({'error': 'Przystanek początkowy nie został znaleziony'}, status=400)
            return
        if to_stop not in data.stops_grouped:
            self.serve_json({'error': 'Przystanek końcowy nie został znaleziony'}, status=400)
            return

        # Maintenance mode (GTFS update running): searches are blocked so
        # the engine never mixes old and half-written data. The frontend
        # blocks the UI too — this guards API-direct callers. The
        # `maintenance` flag tells clients NOT to retry (unlike 429/503
        # shedding, which is transient and retried automatically).
        try:
            maintaining = (gtfs_update.read_state().get('job', {}).get('state')
                           == 'updating')
        except Exception:
            maintaining = False
        if maintaining:
            self.serve_json({
                'error': 'Dane są obecnie aktualizowane. '
                         'Wyszukiwanie tras chwilowo niedostępne.',
                'maintenance': True,
            }, status=503)
            return

        global _route_requests, _route_timeouts
        _route_requests += 1

        def _search_detail(ms, convenient_result=None, cheap_result=None,
                           modes=None):
            if modes is None:
                modes = {
                    'cheap': _mode_summary(cheap_result),
                    'convenient': _mode_summary(convenient_result),
                }
            return {
                'from': from_stop,
                'to': to_stop,
                'ms': ms,
                'modes': modes,
            }

        # Synchronous: compute convenient + cheap, both EXACT, in one call.
        # On 1-core VPS a single worker avoids GIL contention entirely.
        # Outer 30s cap = the product's hard search-time promise; phase
        # budgets inside sum below it so it only fires as a safety net.

        # Operator's own testing is recorded flagged (op=1), never
        # skipped — the panel hides it by default with a toggle.
        _is_op = 1 if _is_operator(self) else 0

        # Warm hit: serve the final serialized payload straight from cache.
        # This skips cache hydration, json.dumps and gzip on every repeat.
        _cache_t0 = time.monotonic()
        cached_json = _route_json_get(from_stop, to_stop)
        if cached_json is not None:
            body, body_gz, modes = cached_json
            _cache_ms = int((time.monotonic() - _cache_t0) * 1000)
            try:
                admin_stats.record_request(
                    'ok', _get_client_ip(self),
                    {'from': from_stop, 'to': to_stop,
                     'ms': _cache_ms, 'modes': modes},
                    op=_is_op)
            except Exception:
                pass
            self._serve_json_bytes(body, body_gz)
            return

        # Warm route cache without a serialized response (first hit after
        # restart): hydrate once, then keep the final bytes for next time.
        cached_pair = pathfinding.get_cached_route_pair(from_stop, to_stop)
        if cached_pair is not None:
            convenient_result, _convenient_error = cached_pair[0]
            cheap_result, _cheap_error = cached_pair[1]
            try:
                short_result, _short_error = pathfinding.get_short_route(
                    from_stop, to_stop)
            except Exception:
                short_result = None
            _cache_ms = int((time.monotonic() - _cache_t0) * 1000)
            self._serve_route_result(
                from_stop, to_stop, convenient_result, cheap_result,
                short_result, _cache_ms, _is_op)
            return

        if getattr(self, '_app_internal', False):
            allowed, reason = _allow_cold_search(
                getattr(self, '_app_session_nonce', None),
                _get_client_ip(self))
            if not allowed:
                if reason == 'minute':
                    self.serve_json({
                        'error': 'Serwer jest chwilowo przeciążony. '
                                 'Spróbuj ponownie za chwilę.',
                    }, status=503, retry_after='10')
                else:
                    self.serve_json({
                        'error': 'Limit wyszukiwań na godzinę został '
                                 'wyczerpany. Spróbuj ponownie później.',
                    }, status=429, retry_after='300')
                return

        _search_t0 = time.monotonic()
        result = run_pathfinding_with_timeout(
            pathfinding.find_route_between_groups,
            from_stop, to_stop,
            timeout=30.0
        )
        _search_ms = int((time.monotonic() - _search_t0) * 1000)

        is_busy = (isinstance(result, tuple) and len(result) == 2
                   and result[0] == 'busy' and result[1] is None)
        is_pair = (isinstance(result, tuple) and len(result) == 2
                   and isinstance(result[0], tuple))
        try:
            if is_busy:
                admin_stats.record_request(
                    'busy', _get_client_ip(self),
                    _search_detail(_search_ms), op=_is_op)
            elif not is_pair:
                admin_stats.record_request(
                    'timeout', _get_client_ip(self),
                    _search_detail(_search_ms), op=_is_op)
        except Exception:
            pass
        if is_busy:
            # Queue shed: tell the client to retry soon (the frontend
            # retries 503s automatically, and the message lands in the
            # frontend's warning-toast branch).
            global _route_busy
            _route_busy += 1
            self.serve_json(
                {'error': 'Serwer jest chwilowo przeciążony. '
                          'Spróbuj ponownie za chwilę.'},
                status=503, retry_after=8)
            return
        if is_pair:
            convenient_pair, cheap_pair = result
        else:
            _route_timeouts += 1
            error_msg = result[1] if isinstance(result, tuple) and len(result) >= 2 else "Timeout lub błąd wyszukiwania"
            self.serve_json({'error': _user_facing_error(error_msg)})
            return

        convenient_result, convenient_error = convenient_pair
        cheap_result, cheap_error = cheap_pair

        if convenient_result is None and cheap_result is None:
            _route_timeouts += 1
            try:
                admin_stats.record_request(
                    'timeout', _get_client_ip(self),
                    _search_detail(_search_ms), op=_is_op)
            except Exception:
                pass
            self.serve_json({'error': _user_facing_error(
                convenient_error or cheap_error
                or "Nie znaleziono trasy między tymi przystankami")})
            return

        # The internal short search also backs the UI's third variant. It
        # normally reuses the A* result from the cold pair computation
        # (cache hit), so asking for it here is cheap.
        try:
            short_result, _short_error = pathfinding.get_short_route(
                from_stop, to_stop)
        except Exception:
            short_result = None

        self._serve_route_result(
            from_stop, to_stop, convenient_result, cheap_result,
            short_result, _search_ms, _is_op)

    def _handle_cost(self, query):
        distance_str = query.get('distance', ['0'])[0]
        valid, distance, error = validate_distance(distance_str)
        if not valid:
            self.serve_json({'error': error}, status=400)
            return
        cost_reg, cost_red = cost.calculate_cost(distance)
        self.serve_json({
            'distance': distance,
            'cost_regular': cost_reg,
            'cost_reduced': cost_red,
        })

    def _handle_shapes(self, query):
        route_id = query.get('route_id', [''])[0]
        if len(route_id) > MAX_ROUTE_ID_LENGTH:
            route_id = route_id[:MAX_ROUTE_ID_LENGTH]
        if not route_id:
            self.serve_json({'error': 'Missing route_id parameter'}, status=400)
            return
        shape = data.route_shapes.get(route_id, [])
        self.serve_json({'route_id': route_id, 'shape': shape})

    def _handle_tiles(self, path):
        """Serve a proxied map tile (disk cache, upstream fallback)."""
        m = _TILE_RE.match(path)
        if not m:
            self.serve_json({'error': 'Invalid tile coordinates'}, status=400)
            return
        z, x, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        retina = m.group(4) or ''
        if z > 19 or x >= (1 << z) or y >= (1 << z):
            self.serve_json({'error': 'Invalid tile coordinates'}, status=400)
            return
        # Cheap endpoint in the generous (non-expensive) per-IP bucket: one
        # map view fetches dozens of tiles, so this must never 429 a page
        # load the way the expensive search endpoints may.
        if not _rate_limit_ok(_get_client_ip(self)):
            self.send_response(429)
            self.send_header('Retry-After', '3')
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            body = '{"error":"Zbyt wiele zapytan. Sprobuj ponownie za chwile."}'.encode()
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self._send_body(body)
            return
        cache_path = _tile_cache_path(z, x, y, retina)
        body = None
        try:
            with open(cache_path, 'rb') as f:
                body = f.read(1 << 21)
        except OSError:
            body = None
        if body is None:
            body = _fetch_upstream_tile(z, x, y, retina, cache_path)
            if body is None:
                self.send_error_page(502)
                return
        self.send_response(200)
        self.send_header('Content-Type', 'image/png')
        self.send_header('Content-Length', str(len(body)))
        self.send_header(
            'Cache-Control', f'public, max-age={TILE_CACHE_MAX_AGE}')
        self.end_headers()
        self._send_body(body)

    def _handle_status(self):
        """Application-level status: version, uptime, cache usage.

        Deliberately excludes host internals (load average, per-process
        CPU) — this endpoint is publicly reachable.  Includes RSS because
        the admin needs to monitor memory on small servers.
        """
        fc_count, fc_bytes, fc_max = pathfinding.find_cache_info()
        rc_count, rc_max, rc_bytes, rc_max_bytes = pathfinding.route_cache_info()
        cheap_searches, cheap_timeouts = pathfinding.cheap_search_info()
        rc_disk, rc_computed = pathfinding.route_cache_origin_info()
        with _route_json_lock:
            route_json_entries = len(_route_json_cache)
        active = 0
        server = getattr(self, 'server', None)
        if server is not None:
            with server._active_lock:
                active = server._active_requests
        try:
            with open('/proc/self/statm') as f:
                rss_pages = int(f.read().split()[1])
            rss_mb = rss_pages * 4 // 1024  # pages * 4KB / 1024 = MB
        except Exception:
            rss_mb = 0
        self.serve_json({
            'version': APP_VERSION,
            'uptime_seconds': int(time.time() - _server_start_time),
            'active_requests': active,
            'max_concurrent': MAX_CONCURRENT_REQUESTS,
            'rss_mb': rss_mb,
            'route_requests': _route_requests,
            'route_timeouts': _route_timeouts,
            'route_busy': _route_busy,
            'routes_from_disk': rc_disk,
            'routes_computed': rc_computed,
            'route_json_cache': {
                'entries': route_json_entries,
                'max': _ROUTE_JSON_CACHE_MAX,
            },
            'memory_limit_mb': MEMORY_LIMIT_MB,
            'cache_db_bytes': pathfinding.cache_db_size(),
            'sweep_lru': pathfinding.sweep_cache_info(),
            'find_cache': {
                'entries': rc_count + fc_count,
                'find_entries': fc_count,
                'find_bytes': fc_bytes,
                'find_max_bytes': fc_max,
                'route_entries': rc_count,
                'route_max': rc_max,
                'route_bytes': rc_bytes,
                'route_max_bytes': rc_max_bytes,
            },
            'cheap': {
                'searches': cheap_searches,
                'timeouts': cheap_timeouts,
            },
        })

    def _handle_stop_info(self, query):
        stop_id = query.get('id', [''])[0]
        if len(stop_id) > MAX_STOP_ID_LENGTH:
            stop_id = stop_id[:MAX_STOP_ID_LENGTH]
        if not stop_id:
            self.serve_json({'error': 'Missing id parameter'}, status=400)
            return
        stop = data.stops_by_id.get(stop_id)
        if stop:
            self.serve_json(stop)
        else:
            self.serve_json({'error': 'Stop not found'}, status=404)

    def _handle_og_image(self, query):
        from_stop = query.get('from', [''])[0]
        to_stop = query.get('to', [''])[0]
        mode = validate_mode(query.get('mode', ['short'])[0])

        valid, error = validate_group_id(from_stop)
        if not valid:
            self.serve_json({'error': error}, status=400)
            return
        valid, error = validate_group_id(to_stop)
        if not valid:
            self.serve_json({'error': error}, status=400)
            return

        parts = self._og_image_parts(from_stop, to_stop, mode)
        try:
            from .og_image import render_route_png
            body = render_route_png(*parts)
            content_type = 'image/png'
        except Exception:
            global _og_png_fallback_logged
            if not _og_png_fallback_logged:
                _og_png_fallback_logged = True
                get_logger('mpk.http').warning(
                    'PNG OG renderer unavailable, serving SVG fallback',
                    exc_info=True)
            body = self._render_og_image_svg(*parts).encode('utf-8')
            content_type = 'image/svg+xml'

        self.send_response(200)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        if content_type == 'image/png':
            cache_control = f'public, max-age={OG_IMAGE_CACHE_MAX_AGE}'
        else:
            # Do not let a temporary renderer failure stick in caches.
            cache_control = 'no-store'
        self.send_header('Cache-Control', cache_control)
        self.end_headers()
        self._send_body(body)

    # ------------------------------------------------------------
    # Response helpers
    # ------------------------------------------------------------
    def _security_headers(self):
        """Add security headers to a response."""
        # Per-response CSP override (used by /panel: its page is a sealed,
        # self-contained document with inline <style> + nonce'd <script>).
        override = getattr(self, '_csp_policy', None)
        if override:
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('X-Frame-Options', 'DENY')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Content-Security-Policy', override)
            return
        # Reuse a nonce generated earlier during request handling (HTML
        # injection) so header and body always agree.
        nonce = getattr(self, '_csp_nonce', None) or generate_nonce()
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Strict-Transport-Security',
                         'max-age=63072000; includeSubDomains')
        self.send_header(
            'Content-Security-Policy',
            "default-src 'self'; "
            f"script-src 'self' 'nonce-{nonce}'; "
            "style-src 'self'; "
            # No https: here on purpose — even map tiles are served from
            # our own origin (/api/tiles), so the browser needs no
            # third-party image source at all.
            "img-src 'self' data:; "
            "connect-src 'self'; "
            "font-src 'self'; "
            "frame-ancestors 'none'; "
            "base-uri 'self'; "
            "form-action 'self'"
        )
        # Store nonce for use in templates
        self._csp_nonce = nonce

    def end_headers(self):
        """Send security headers on ALL responses."""
        self._headers_sent = True
        self._security_headers()
        self.send_header('X-App-Version', APP_VERSION)
        if getattr(self, 'close_connection', False):
            self.send_header('Connection', 'close')
        super().end_headers()

    def serve_json(self, data_obj, status=200, retry_after=None):
        """Serve JSON response with optional gzip compression."""
        body = json.dumps(data_obj, ensure_ascii=False).encode('utf-8')
        accept = self.headers.get('Accept-Encoding', '')
        if len(body) > 1024 and 'gzip' in accept:
            body = gzip.compress(body, compresslevel=6)
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Encoding', 'gzip')
            self.send_header('Vary', 'Accept-Encoding')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-cache')
            if retry_after:
                self.send_header('Retry-After', str(retry_after))
            self.end_headers()
        else:
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Vary', 'Accept-Encoding')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-cache')
            if retry_after:
                self.send_header('Retry-After', str(retry_after))
            self.end_headers()
        self._send_body(body)

    def _serve_json_bytes(self, body, body_gz):
        """Serve pre-serialized JSON, gzipped when the client accepts it."""
        accept = self.headers.get('Accept-Encoding', '')
        if 'gzip' in accept and body_gz is not body:
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Encoding', 'gzip')
            self.send_header('Vary', 'Accept-Encoding')
            self.send_header('Content-Length', str(len(body_gz)))
            self.send_header('Cache-Control', 'no-cache')
            self.end_headers()
            self._send_body(body_gz)
        else:
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Vary', 'Accept-Encoding')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-cache')
            self.end_headers()
            self._send_body(body)

    def _serve_route_result(self, from_stop, to_stop,
                            convenient_result, cheap_result, short_result,
                            elapsed_ms, is_operator):
        """Record stats, cache the final bytes, and serve all variants."""
        modes = {
            'cheap': _mode_summary(cheap_result),
            'convenient': _mode_summary(convenient_result),
        }
        try:
            admin_stats.record_request(
                'ok', _get_client_ip(self),
                {'from': from_stop, 'to': to_stop,
                 'ms': elapsed_ms, 'modes': modes},
                op=is_operator)
        except Exception:
            pass

        body, body_gz = _encode_json_pair({
            'convenient': convenient_result,
            'cheap': cheap_result,
            'short': short_result,
        })
        if (convenient_result is not None and cheap_result is not None
                and short_result is not None):
            _route_json_put(from_stop, to_stop, (body, body_gz, modes))
        self._serve_json_bytes(body, body_gz)

    def serve_json_cached(self, path):
        """Serve pre-computed JSON for static endpoints."""
        global _cached_stops_json, _cached_routes_json
        global _cached_stops_json_gz, _cached_routes_json_gz

        if path == '/api/stops':
            if _cached_stops_json is None:
                _build_stops_json()
            body = _cached_stops_json
            body_gz = _cached_stops_json_gz
        elif path == '/api/routes':
            if _cached_routes_json is None:
                _build_routes_json()
            body = _cached_routes_json
            body_gz = _cached_routes_json_gz
        else:
            return

        accept = self.headers.get('Accept-Encoding', '')
        feed_version = (data.feed_metadata or {}).get('version', '')
        etag = '"%s-%s"' % (
            feed_version or APP_VERSION,
            path.strip('/').replace('/', '-'))
        if_none_match = self.headers.get('If-None-Match', '').strip()
        if if_none_match.startswith('W/'):
            # Cloudflare weakens ETags on compressed responses; GET uses
            # weak comparison, so accept both forms.
            if_none_match = if_none_match[2:].strip()
        if if_none_match in (etag, '*'):
            self.send_response(304)
            self.send_header('ETag', etag)
            self.send_header('Cache-Control', 'public, max-age=3600')
            self.send_header('Vary', 'Accept-Encoding')
            self.end_headers()
            return

        if 'gzip' in accept:
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Encoding', 'gzip')
            self.send_header('Vary', 'Accept-Encoding')
            self.send_header('ETag', etag)
            self.send_header('Content-Length', str(len(body_gz)))
            self.send_header('Cache-Control', 'public, max-age=3600')
            self.end_headers()
            self._send_body(body_gz)
        else:
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Vary', 'Accept-Encoding')
            self.send_header('ETag', etag)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'public, max-age=3600')
            self.end_headers()
            self._send_body(body)

    def send_error_page(self, code):
        """Send a minimal error response."""
        self.send_response(code)
        self.send_header('Content-Type', 'text/plain; charset=utf-8')
        self.send_header('Content-Length', '0')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()

    # ------------------------------------------------------------
    # OG image generation
    # ------------------------------------------------------------
    def _og_image_parts(self, from_stop_id, to_stop_id, mode):
        """Resolve names and the normal cached fare for a preview."""
        from_name = "Przystanek początkowy"
        to_name = "Przystanek końcowy"
        cost_text = ""

        if from_stop_id and to_stop_id:
            from_group = data.stops_grouped.get(from_stop_id)
            to_group = data.stops_grouped.get(to_stop_id)
            if from_group:
                from_name = from_group['name']
            if to_group:
                to_name = to_group['name']
            # READ-ONLY: the OG preview mirrors the route the user is
            # currently viewing, so it only reuses the already-computed
            # result from the route cache — it must never trigger a search
            # (a crawler hitting this URL could otherwise burn CPU for 30s).
            # Uncomputed pairs simply get a preview without the cost line.
            if mode not in ('cheap', 'convenient'):
                mode = 'cheap'
            result, _err = pathfinding.get_cached_route_result(
                from_stop_id, to_stop_id, mode)
            if result:
                cost_text = _format_normal_fare(result['cost_regular'])

        return from_name, to_name, cost_text

    def _render_og_image_svg(self, from_name, to_name, cost_text):
        """Render the SVG fallback used when Pillow is unavailable."""
        font_family = "Selawik, 'Segoe UI', Arial, Helvetica, sans-serif"

        def esc(value):
            return html.escape(str(value), quote=True)

        def name_lines(name):
            name = " ".join(str(name or "").split()) or "Przystanek"
            if " / " in name:
                left, right = name.split(" / ", 1)
                return [left + " /", right]
            if " do " in name and len(name) > 30:
                left, right = name.split(" do ", 1)
                return [left, "do " + right]
            if len(name) > 30:
                cut = name[:30].rfind(" ")
                if cut > 8:
                    return [name[:cut], name[cut + 1:]]
            return [name]

        def name_svg(name, x, first_y, second_y):
            lines = name_lines(name)
            ys = [first_y, second_y]
            if len(lines) == 1:
                ys = [round((first_y + second_y) / 2)]
            parts = []
            for line, y in zip(lines, ys):
                fit = ""
                if _estimate_bold_text_width(line, 40) > 600:
                    fit = ' textLength="540" lengthAdjust="spacingAndGlyphs"'
                parts.append(
                    f'  <text x="{x}" y="{y}" font-family="{font_family}" '
                    f'font-size="40" font-weight="bold" fill="#333333"{fit}>'
                    f'{esc(line)}</text>\n')
            return "".join(parts)

        if cost_text:
            parts = cost_text.rsplit(" ", 1)
            if len(parts) == 2 and parts[1] == "zł":
                number, currency = parts
            else:
                number, currency = cost_text, ""
            price_font = 128
            est = _estimate_bold_text_width(number, price_font)
            if est > 340:
                price_font = max(64, int(price_font * 340 / est))
                est = _estimate_bold_text_width(number, price_font)
            currency_size = max(24, round(price_font * 0.27))
            price_svg = (
                f'  <text x="752" y="515" font-family="{font_family}" '
                f'font-size="{price_font}" font-weight="bold" fill="#ffffff">'
                f'{esc(number)}</text>\n')
            if currency:
                price_svg += (
                    f'  <text x="{752 + int(est) + 20}" y="515" '
                    f'font-family="{font_family}" font-size="{currency_size}" '
                    f'font-weight="bold" fill="#e8f4fd">{esc(currency)}</text>\n')
        else:
            price_svg = (
                f'  <text x="752" y="515" font-family="{font_family}" '
                f'font-size="56" font-weight="bold" fill="#ffffff">'
                f'Sprawdź cenę</text>\n')

        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 630">\n'
            '  <defs>\n'
            '    <linearGradient id="panel" x1="0" y1="0" x2="0" y2="1">\n'
            '      <stop offset="0%" stop-color="#1a5276"/>\n'
            '      <stop offset="100%" stop-color="#123f5e"/>\n'
            '    </linearGradient>\n'
            '    <filter id="shadow" x="-20%" y="-20%" width="140%" height="140%">\n'
            '      <feDropShadow dx="0" dy="14" stdDeviation="14" '
            'flood-color="#142d46" flood-opacity="0.35"/>\n'
            '    </filter>\n'
            '  </defs>\n'
            '  <rect width="1200" height="630" fill="#f5f5f5"/>\n'
            '  <rect x="712" y="36" width="452" height="558" rx="30" '
            'fill="url(#panel)" filter="url(#shadow)"/>\n'
            '\n'
            f'  <text x="64" y="80" font-family="{font_family}" font-size="24" '
            'font-weight="bold" fill="#1a5276">TARYFA ODLEGŁOŚCIOWA</text>\n'
            '  <line x1="64" y1="110" x2="672" y2="110" '
            'stroke="#d6e6f5" stroke-width="2"/>\n'
            '  <line x1="64" y1="224" x2="64" y2="337" '
            'stroke="#2874a6" stroke-width="3"/>\n'
            '  <circle cx="64" cy="203" r="21" fill="#1a5276"/>\n'
            f'  <text x="64" y="209" font-family="{font_family}" font-size="17" '
            'font-weight="bold" fill="#ffffff" text-anchor="middle">A</text>\n'
            '  <circle cx="64" cy="358" r="21" fill="#1a5276"/>\n'
            f'  <text x="64" y="364" font-family="{font_family}" font-size="17" '
            'font-weight="bold" fill="#ffffff" text-anchor="middle">B</text>\n'
            f'{name_svg(from_name, 128, 190, 235)}'
            f'{name_svg(to_name, 128, 345, 390)}'
            '  <line x1="64" y1="520" x2="672" y2="520" '
            'stroke="#d6e6f5" stroke-width="2"/>\n'
            '  <g transform="translate(64,552) scale(0.9)">\n'
        )
        logo_inner = _extract_svg_inner(data.logo_svg_content)
        logo_inner = sanitize_svg(logo_inner)
        svg += f'  {logo_inner.strip()}\n'
        svg += '  </g>\n'
        svg += (
            f'  <text x="134" y="587" font-family="{font_family}" font-size="30" '
            'font-weight="bold" fill="#1a5276">zaileprzeja.de</text>\n'
            '\n'
            f'  <text x="752" y="160" font-family="{font_family}" font-size="32" '
            'font-weight="bold" fill="#ffffff">KRAKÓW</text>\n'
            '  <line x1="752" y1="190" x2="1124" y2="190" '
            'stroke="#5dade2" stroke-width="2"/>\n'
            f'  <text x="752" y="239" font-family="{font_family}" font-size="26" '
            'font-weight="bold" fill="#e8f4fd">NORMALNY</text>\n'
            f'  <text x="752" y="380" font-family="{font_family}" font-size="22" '
            'font-weight="bold" fill="#e8f4fd">CENA</text>\n'
            f'{price_svg}'
            '</svg>'
        )
        return svg

    def _generate_og_image_svg(self, from_stop_id, to_stop_id, mode):
        """Generate the SVG fallback for an OG preview."""
        return self._render_og_image_svg(
            *self._og_image_parts(from_stop_id, to_stop_id, mode))

    def log_message(self, format, *args):
        """Log API errors and expensive requests; keep cheap chatter at DEBUG."""
        msg = format % args
        # Idle keep-alive sockets hit the 15s timeout by design; not an error.
        if msg.startswith('Request timed out'):
            return
        if '/api/' not in msg:
            return

        match = re.search(r'"\s+(\d{3})\s', msg)
        status = int(match.group(1)) if match else 0
        expensive = ('/api/find-route' in msg or '/api/og-image' in msg
                     or '/api/admin' in msg)
        if status >= 400 or expensive or 'Error' in msg or 'error' in msg:
            get_logger('mpk.http').info('HTTP access: %s', msg)
        else:
            get_logger('mpk.http').debug('HTTP access: %s', msg)

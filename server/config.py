"""Centralized configuration for MPK Kraków Ticket Calculator.

All magic numbers, timeouts, and tunable parameters are defined here.
"""

import os

# ============================================================
# Server Configuration
# ============================================================
DEFAULT_PORT = int(os.environ.get('PORT', 8080))
# Searches hold their HTTP thread for up to 30s, so the cap must leave
# room for everyone else's static/page requests during that window.
# HTTP/1.1 keep-alive also counts idle origin connections here; the
# pathfinding queue still sheds expensive work separately.
MAX_CONCURRENT_REQUESTS = 48
REQUEST_QUEUE_SIZE = 64

# ============================================================
# Rate Limiting
# ============================================================
RATE_LIMIT_WINDOW_SECONDS = 30.0
# One page load issues ~12 requests (HTML + CSS + JS + icons); the limit
# must comfortably cover a few loads in a row from one IP.
RATE_LIMIT_MAX_REQUESTS = 120
RATE_LIMIT_EXPENSIVE_MAX_REQUESTS = 12
RATE_LIMIT_CLEANUP_INTERVAL_SECONDS = 60.0
RATE_LIMIT_STALE_CUTOFF_MULTIPLIER = 3  # entries older than window * this are stale

# ============================================================
# Public API / internal app API
# ============================================================
# The JSON API is an optional feature. Repo default: enabled (true) so
# self-hosters get the documented API. The official deployment sets
# PUBLIC_API_ENABLED=false in server.env; the web UI then uses /_app/*
# with a signed same-origin session cookie.
PUBLIC_API_ENABLED = os.environ.get(
    'PUBLIC_API_ENABLED', 'true').strip().lower() not in (
        '0', 'false', 'no', 'off')
APP_SESSION_COOKIE = 'zip_session'
APP_SESSION_MAX_AGE_SECONDS = 24 * 60 * 60
APP_FIND_RATE_LIMIT_MAX = 6
APP_FIND_RATE_LIMIT_WINDOW_SECONDS = 30.0
APP_COLD_SEARCH_HOUR_MAX = 30
APP_COLD_SEARCH_HOUR_WINDOW_SECONDS = 3600.0
APP_COLD_SEARCH_MINUTE_MAX = 20
APP_COLD_SEARCH_MINUTE_WINDOW_SECONDS = 60.0

# ============================================================
# Pathfinding / A* Configuration
# ============================================================
# A* safety limits
ASTAR_MAX_ITERATIONS = 200000
# Short (distance) A* budget: it is an internal upper-bound provider for the
# exact fare searches, not a user-facing mode. Phase budgets sum well below
# the 30s outer request timeout (8 + 8 + 10 = 26s + result-build overhead).
ASTAR_TIMEOUT_SECONDS = 8

# Exact Pareto fare-search budgets (per phase, wall clock). On timeout the
# phase returns an ERROR — exact-only product, no approximate fallbacks.
CHEAP_SEARCH_MAX_SECONDS = 10.0
CONVENIENT_SEARCH_MAX_SECONDS = 8.0
CHEAP_SEARCH_CONCURRENCY = 1  # ≤ PATHFINDING_EXECUTOR_WORKERS (RAM first)
CHEAP_HEURISTIC_CACHE_MAX = 14000  # LRU cache: key space ~13,680

# Memory protection: RSS threshold (MB) — A* bails out to avoid OOM on
# small servers.  Use current RSS (via /proc/self/statm) not peak (ru_maxrss)
# because peak never decreases and would kill every search after first spike.
# 150 MB leaves headroom on a 256 MB box (server base ~76 MB + system);
# the check runs every 1000 pops, so spikes between checks must also fit.
MEMORY_LIMIT_MB = int(os.environ.get('MEMORY_LIMIT_MB', 150))

# "Convenient" route: exact objective = fare + this penalty per boarding.
# Each transfer is "worth" this much extra zł — tunes the balance between
# ticket price and number of rides (higher = fewer transfers, pricier).
CONVENIENT_BOARDING_PENALTY_ZL = 2.0

# Executor threads running pathfinding. The GIL serialises CPU-bound
# searches anyway (total throughput is the same for any pool size), and a
# single worker halves the worst-case RAM (two concurrent hard searches
# could each approach MEMORY_LIMIT_MB before bailing). Peak bursts shed
# fast with 503 + Retry-After instead, and the frontend retries them.
PATHFINDING_EXECUTOR_WORKERS = 1
# Peak shedding: when this many searches are already WAITING in the
# executor queue, new requests fail fast with 503 + Retry-After instead of
# sitting 30s for a guaranteed timeout. The frontend retries 503s
# automatically, and by then earlier results are cached / dedup applies.
PATHFINDING_QUEUE_SHED = 2

# Cache configuration (byte budgets can be tuned via environment variables)
FIND_CACHE_MAX_BYTES = int(os.environ.get('FIND_CACHE_MAX_BYTES', 20 * 1024 * 1024))

ROUTE_CACHE_MAX_ENTRIES = 5000
ROUTE_CACHE_MAX_BYTES = int(os.environ.get('ROUTE_CACHE_MAX_BYTES', 25 * 1024 * 1024))

# Transfer time (5 minutes in seconds)
TRANSFER_TIME_SECONDS = 300

# ============================================================
# Tile Proxy (privacy)
# ============================================================
# Map tiles are served from our own origin (/api/tiles/vN/...) so the
# visitor's browser never contacts the tile provider directly — no
# third-party IP / User-Agent / tile-coordinate leak. {r} is '' or '@2x'.
#
# CARTO raster basemaps require an API key (free, request at
# https://carto.com/basemaps/apikey). The key lives ONLY here (env) —
# it must never appear in frontend code. Without it the proxy answers
# 502 instead of caching watermarked "api key required" tiles.
TILE_UPSTREAM_TEMPLATE = os.environ.get(
    'TILE_UPSTREAM_TEMPLATE',
    'https://a.basemaps.cartocdn.com/light_all/{z}/{x}/{y}{r}.png')
TILE_API_KEY = os.environ.get('TILE_API_KEY', '')
# Bump to abandon the on-disk cache AND browser caches (URL change busts
# the long-lived Cache-Control). Needed when cached tiles go bad
# (e.g. upstream watermark) or the tile style changes.
TILE_CACHE_VERSION = 'v2'
TILE_CACHE_MAX_BYTES = int(os.environ.get('TILE_CACHE_MAX_BYTES', 50 * 1024 * 1024))
TILE_UPSTREAM_TIMEOUT_SECONDS = float(os.environ.get('TILE_UPSTREAM_TIMEOUT_SECONDS', 10))
TILE_CACHE_MAX_AGE = 604800  # 7 days, public

# ============================================================
# Admin Stats Retention (privacy)
# ============================================================
# Raw request/visit events (the ones carrying salted IP hashes) older
# than this are automatically deleted — but each complete day is first
# aggregated into daily_rollup (per-day counts, no identifiers), kept
# forever so the admin panel shows the whole history.
STATS_RETENTION_DAYS = int(os.environ.get('STATS_RETENTION_DAYS', 90))

# ============================================================
# Static File Serving
# ============================================================
STATIC_CACHE_MAX_AGE_VERSIONED = 31536000  # 1 year for versioned assets
STATIC_CACHE_MAX_AGE_UNVERSIONED = 3600    # 1 hour for unversioned assets
OG_IMAGE_CACHE_MAX_AGE = 3600              # 1 hour
FAVICON_CACHE_MAX_AGE = 86400              # 1 day

# ============================================================
# Search Configuration
# ============================================================
SEARCH_MIN_QUERY_LENGTH = 2
SEARCH_MAX_QUERY_LENGTH = 100
SEARCH_MAX_RESULTS = 50
SEARCH_PREFIX_MAX_LENGTH = 5

# ============================================================
# Logging
# ============================================================
LOG_LEVEL = os.environ.get('LOG_LEVEL', 'INFO')

# ============================================================
# Security
# ============================================================
CSP_NONCE_BYTES = 16
# Canonical public origin used for absolute URLs (OG meta, OG images).
PUBLIC_BASE_URL = os.environ.get('PUBLIC_BASE_URL', 'https://zaileprzeja.de').rstrip('/')
# Set TRUST_PROXY_HEADERS=true only behind a reverse proxy that overwrites
# X-Real-IP / X-Forwarded-For; when exposed directly the socket address is
# used so a spoofed header cannot rotate rate-limit buckets.
TRUST_PROXY_HEADERS = os.environ.get('TRUST_PROXY_HEADERS', 'false').lower() in ('1', 'true', 'yes')
BLOCKED_PATH_PREFIXES = ('/.', '/_')
BLOCKED_PATHS = (
    '/.env', '/.env.old', '/.env.local', '/.env.production', '/.env.development',
    '/.env.backup', '/.env.bak', '/.env.config', '/.env.staging',
    '/.git', '/.git/', '/.git/config', '/.git/HEAD',
    '/.htaccess', '/.htpasswd',
    '/.vscode', '/.vscode/', '/.vscode/sftp.json',
    '/wp-admin', '/wp-login.php', '/xmlrpc.php',
    '/admin', '/phpmyadmin',
    '/cgi-bin', '/scripts',
    '/server-status', '/server-info',
    '/favicon.ico',
)

# Bot user agents for crawler detection
BOT_USER_AGENTS = [
    'facebookexternalhit', 'twitterbot', 'linkedinbot', 'slackbot',
    'telegrambot', 'discordbot', 'whatsapp', 'skypeuripreview',
    'applebot', 'bingbot', 'googlebot', 'yandexbot', 'duckduckbot',
    'facebot', 'meta-externalagent',
    # Mastodon/Bluesky previews fetch with their own UAs; without these the
    # route-specific title/image would fall back to the generic homepage card.
    'mastodon', 'bluesky', 'cardyb',
]

# Friendly labels for the panel's bot breakdown. First match wins.
BOT_LABELS = (
    ('facebookexternalhit', 'Facebook'),
    ('facebot', 'Facebook'),
    ('meta-externalagent', 'Meta'),
    ('googlebot', 'Googlebot'),
    ('google-inspectiontool', 'Google'),
    ('bingbot', 'Bingbot'),
    ('applebot', 'Applebot'),
    ('twitterbot', 'X/Twitter'),
    ('linkedinbot', 'LinkedIn'),
    ('slackbot', 'Slack'),
    ('telegrambot', 'Telegram'),
    ('discordbot', 'Discord'),
    ('whatsapp', 'WhatsApp'),
    ('skypeuripreview', 'Skype'),
    ('yandexbot', 'Yandex'),
    ('duckduckbot', 'DuckDuckGo'),
    ('mastodon', 'Mastodon'),
    ('bluesky', 'Bluesky'),
    ('cardyb', 'Bluesky'),
    ('redditbot', 'Reddit'),
    ('pinterestbot', 'Pinterest'),
    ('ahrefsbot', 'Ahrefs'),
    ('semrushbot', 'Semrush'),
    ('dotbot', 'Moz'),
    ('petalbot', 'PetalBot'),
    ('bytespider', 'Bytespider'),
    ('gptbot', 'OpenAI'),
    ('chatgpt-user', 'OpenAI'),
    ('claudebot', 'Anthropic'),
    ('perplexitybot', 'Perplexity'),
    ('commoncrawl', 'Common Crawl'),
    ('curl/', 'curl'),
    ('python-requests', 'Python'),
    ('wget/', 'Wget'),
    ('go-http-client', 'Go'),
)
BOT_GENERIC_MARKERS = ('bot', 'crawler', 'spider', 'preview')

# ============================================================
# Input Validation
# ============================================================
GROUP_ID_PATTERN = r'^group_\d+$'
MAX_GROUP_ID_LENGTH = 64
MAX_DISTANCE_PARAM_LENGTH = 32
MAX_ROUTE_ID_LENGTH = 64
MAX_STOP_ID_LENGTH = 64

# ============================================================
# File Paths
# ============================================================
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROCESSED_DIR = os.path.join(BASE_DIR, 'processed')
PUBLIC_DIR = os.path.join(BASE_DIR, 'public')
PRICING_PATH = os.path.join(BASE_DIR, 'pricing.json')

# ============================================================
# Application Version
# ============================================================
APP_VERSION = "2.7.0"

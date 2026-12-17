"""HTTP endpoint tests for server.handler.

Boots the real ThreadedHTTPServer on an ephemeral port and exercises the
API endpoints. These tests exist because the two P0 regressions (broken
stops search, broken og-image) lived entirely in the handler layer and
were invisible to the earlier unit tests.

Run:  python3 -m unittest discover -s tests
"""

import gzip
import json
import re
import sys
import os
import threading
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server.handler import MPKRequestHandler
from server.pathfinding import find_route_between_groups, init_pathfinding
from server.config import APP_VERSION
from server import data

# populate the pathfinding module state (server.py normally does this)
init_pathfinding(
    data.adjacency, data.stops_by_id, data.stops_grouped,
    data.stop_to_group, data.routes_by_id, data.route_shapes,
)


class TestHandlerEndpoints(unittest.TestCase):
    """End-to-end HTTP tests against the real server."""

    @classmethod
    def setUpClass(cls):
        from http.server import HTTPServer
        from socketserver import ThreadingMixIn

        class TestServer(ThreadingMixIn, HTTPServer):
            daemon_threads = True
            _active_lock = threading.Lock()
            _active_requests = 0

        cls.server = TestServer(('127.0.0.1', 0), MPKRequestHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f'http://127.0.0.1:{cls.port}'

        # Pick two connected nearby groups for route tests
        group_ids = list(data.stops_grouped.keys())[:50]
        cls.from_id = group_ids[0]
        cls.to_id = group_ids[1]
        # Find a pair guaranteed to have a route: walk until one is found
        for gid in group_ids[2:]:
            conv_pair, _ = find_route_between_groups(cls.from_id, gid, mode='both')
            if conv_pair[0] is not None and conv_pair[0]['path']:
                cls.to_id = gid
                break

    def setUp(self):
        # świeży token-bucket rate limitera na każdy test — inaczej seria
        # żądań "expensive" w obrębie klasy wpada w limit 12/30s
        from server import handler as handler_mod
        handler_mod._rate_limits.clear()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def _get(self, path, headers=None):
        req = urllib.request.Request(self.base + path, headers=headers or {})
        with urllib.request.urlopen(req, timeout=30) as resp:
            self._last_headers = dict(resp.headers)
            return resp.status, self._last_headers, resp.read()

    def _assert_png(self, headers, body):
        self.assertEqual(headers.get('Content-Type'), 'image/png')
        self.assertTrue(body.startswith(b'\x89PNG\r\n\x1a\n'))
        self.assertEqual(int.from_bytes(body[16:20], 'big'), 1200)
        self.assertEqual(int.from_bytes(body[20:24], 'big'), 630)

    def _app_cookie(self):
        _status, headers, _body = self._get('/')
        set_cookie = next(
            (value for key, value in headers.items()
             if key.lower() == 'set-cookie'), '')
        self.assertIn('zip_session=', set_cookie)
        return set_cookie.split(';', 1)[0]

    # ------------------------------------------------------------
    # P0 regressions
    # ------------------------------------------------------------
    def test_stops_search_returns_array(self):
        """Regression: search previously raised AttributeError and returned
        a 200 JSON error body instead of results."""
        status, _, body = self._get('/api/stops/search?q=dworzec')
        self.assertEqual(status, 200)
        results = json.loads(body)
        self.assertIsInstance(results, list)
        self.assertGreater(len(results), 0)
        self.assertIn('id', results[0])
        self.assertTrue(results[0]['id'].startswith('group_'))
        self.assertIn('name', results[0])

    def test_stops_search_short_query(self):
        """Queries shorter than 2 chars return an empty list."""
        status, _, body = self._get('/api/stops/search?q=d')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), [])

    def test_stops_search_by_code(self):
        """Stop-code search (e.g. platform numbers) also works."""
        status, _, body = self._get('/api/stops/search?q=101')
        self.assertEqual(status, 200)
        results = json.loads(body)
        self.assertIsInstance(results, list)
        # Some codes are names — just verify the endpoint doesn't crash
        # and truncates to at most 50 entries.
        self.assertLessEqual(len(results), 50)

    def test_stops_etag_revalidation(self):
        """After the 1h cache window the browser revalidates for free."""
        status, headers, _ = self._get('/api/stops')
        self.assertEqual(status, 200)
        etag = headers.get('ETag')
        self.assertTrue(etag)
        for candidate in (etag, 'W/' + etag):
            try:
                status, headers, body = self._get(
                    '/api/stops', {'If-None-Match': candidate})
            except urllib.error.HTTPError as e:
                status, headers, body = e.code, dict(e.headers), e.read()
            self.assertEqual(status, 304)
            self.assertEqual(body, b'')
            self.assertEqual(headers.get('ETag'), etag)

    def test_content_pages_are_indexable_html(self):
        """SEO pages render the markdown as real HTML with canonical URLs,
        FAQ structured data, and links from the main page + sitemap."""
        for path, needle in (
            ('/o-taryfie', '1 kwietnia 2027'),
            ('/faq', 'Najczęściej zadawane pytania'),
            ('/autor', 'O autorze'),
            ('/prywatnosc', 'Prywatność'),
        ):
            status, headers, body = self._get(path)
            self.assertEqual(status, 200)
            self.assertIn('text/html', headers.get('Content-Type', ''))
            text = body.decode('utf-8')
            self.assertIn(needle, text)
            self.assertIn(
                f'<link rel="canonical" href="https://zaileprzeja.de{path}">',
                text)
            self.assertIn('/pages.min.css', text)
            self.assertIn('<nav class="site-nav"', text)
        # Trailing slash works too.
        status, _, body = self._get('/o-taryfie/')
        self.assertEqual(status, 200)
        self.assertIn('1 kwietnia 2027', body.decode('utf-8'))

        _, _, faq = self._get('/faq')
        faq_text = faq.decode('utf-8')
        self.assertIn('"@type": "FAQPage"', faq_text)
        self.assertIn('"@type": "Question"', faq_text)

        _, _, home = self._get('/')
        home_text = home.decode('utf-8')
        for path in ('/o-taryfie', '/faq', '/prywatnosc', '/autor'):
            self.assertIn(f'href="{path}"', home_text)
        self.assertIn('1 kwietnia 2027', home_text)

        _, _, sitemap = self._get('/sitemap.xml')
        sitemap_text = sitemap.decode('utf-8')
        for path in ('/o-taryfie', '/faq', '/prywatnosc', '/autor'):
            self.assertIn(f'https://zaileprzeja.de{path}<', sitemap_text)

    def test_http11_keep_alive(self):
        """Cloudflare can reuse one origin connection for several requests."""
        import http.client
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        try:
            conn.request('GET', '/api/version')
            first = conn.getresponse()
            self.assertEqual(first.status, 200)
            self.assertEqual(first.version, 11)
            self.assertFalse(first.will_close)
            first.read()

            conn.request('GET', '/api/health')
            second = conn.getresponse()
            self.assertEqual(second.status, 200)
            self.assertFalse(second.will_close)
            second.read()
        finally:
            conn.close()

    def test_post_closes_keep_alive_connection(self):
        """Unread POST bytes must never be parsed as the next request."""
        import http.client
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        try:
            conn.request('POST', '/api/not-admin', body=b'x' * 8192)
            response = conn.getresponse()
            self.assertEqual(response.status, 405)
            self.assertTrue(response.will_close)
            response.read()
        finally:
            conn.close()

    @unittest.skipIf(os.name == 'nt', 'Windows raises ConnectionAbortedError when the server closes a socket with an unread body')
    def test_get_with_body_closes_keep_alive_connection(self):
        """GET bodies are ignored by the handler, so the socket must close."""
        import http.client
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        try:
            conn.request('GET', '/api/version', body=b'x' * 10)
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            self.assertTrue(response.will_close)
            self.assertEqual(response.getheader('Connection'), 'close')
            response.read()
        finally:
            conn.close()

    def test_og_image_returns_png(self):
        """Social crawlers reject SVG; the endpoint must serve a raster card."""
        status, headers, body = self._get(
            f'/api/og-image?from={self.from_id}&to={self.to_id}&mode=short')
        self.assertEqual(status, 200)
        self._assert_png(headers, body)
        self.assertGreater(len(body), 20000)

    def test_og_image_svg_fallback_is_valid_xml(self):
        """The SVG fallback must stay parseable if Pillow is unavailable.

        Regression: the inlined logo uses an Inkscape namespaced export
        (<svg:svg ...> with <svg:rect> children). The old root-strip left an
        unbound svg: prefix and a leaked </svg:svg>, so the whole document
        was unparseable — <img> rejected it and the share dialog showed
        'Podgląd niedostępny' instead of the preview."""
        import xml.etree.ElementTree as ET
        from server import handler as handler_mod
        svg = handler_mod.MPKRequestHandler._generate_og_image_svg(
            object.__new__(handler_mod.MPKRequestHandler),
            self.from_id, self.to_id, 'cheap')
        ET.fromstring(svg.encode('utf-8'))
        self.assertNotIn('svg:', svg)

    def test_og_image_falls_back_to_svg_without_pillow(self):
        """A missing/broken renderer must not turn embeds into a 500."""
        import xml.etree.ElementTree as ET
        from server import og_image

        def broken(*_args):
            raise RuntimeError('Pillow unavailable')

        original = og_image.render_route_png
        og_image.render_route_png = broken
        try:
            status, headers, body = self._get(
                f'/api/og-image?from={self.from_id}&to={self.to_id}&mode=cheap')
        finally:
            og_image.render_route_png = original
        self.assertEqual(status, 200)
        self.assertEqual(headers.get('Content-Type'), 'image/svg+xml')
        self.assertEqual(headers.get('Cache-Control'), 'no-store')
        ET.fromstring(body)
        self.assertNotIn(b'svg:', body)

    def test_og_image_uses_normal_fare_only(self):
        """The social card shows the normal fare, never the reduced one."""
        from server import pathfinding as pf_mod
        from server import handler as handler_mod
        orig = pf_mod.get_cached_route_result
        pf_mod.get_cached_route_result = lambda *a: (
            {'cost_regular': 19.5, 'cost_reduced': 9.75}, None)
        try:
            svg = handler_mod.MPKRequestHandler._generate_og_image_svg(
                object.__new__(handler_mod.MPKRequestHandler),
                self.from_id, self.to_id, 'cheap')
        finally:
            pf_mod.get_cached_route_result = orig
        self.assertIn('19,50', svg)
        self.assertNotIn('9,75', svg)
        self.assertNotIn('ulgowy', svg)

    def test_normal_fare_formatter(self):
        from server.handler import _format_normal_fare
        self.assertEqual(_format_normal_fare(19.5), '19,50 zł')
        self.assertEqual(_format_normal_fare(None), '')

    def test_og_image_with_invalid_stops(self):
        """Invalid stop ids degrade gracefully (no crash, no route info)."""
        status, headers, body = self._get(
            '/api/og-image?from=group_999999&to=group_888888&mode=short')
        self.assertEqual(status, 200)
        self._assert_png(headers, body)

    def test_static_og_image_is_png(self):
        status, headers, body = self._get('/og-image.png?v=' + APP_VERSION)
        self.assertEqual(status, 200)
        self._assert_png(headers, body)
        self.assertIn('immutable', headers.get('Cache-Control', ''))

    def test_app_api_requires_session(self):
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self._get('/_app/version')
        self.assertEqual(cm.exception.code, 401)
        cm.exception.read()
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self._get('/_app/version', {'Cookie': 'zip_session=1.bad.bad'})
        self.assertEqual(cm.exception.code, 401)
        cm.exception.read()

    def test_app_api_works_with_session_cookie(self):
        cookie = self._app_cookie()
        status, _headers, body = self._get('/_app/version', {'Cookie': cookie})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)['version'], APP_VERSION)
        status, _headers, body = self._get('/_app/status', {'Cookie': cookie})
        self.assertEqual(status, 200)
        self.assertIn('uptime_seconds', json.loads(body))

    def test_public_api_disabled_hides_json_endpoints(self):
        from server import handler as handler_mod
        original = handler_mod.PUBLIC_API_ENABLED
        handler_mod.PUBLIC_API_ENABLED = False
        try:
            with self.assertRaises(urllib.error.HTTPError) as cm:
                self._get('/api/stops')
            self.assertEqual(cm.exception.code, 404)
            cm.exception.read()
            status, _headers, _body = self._get('/api/health')
            self.assertEqual(status, 200)
            status, _headers, body = self._get('/api/version')
            self.assertEqual(json.loads(body)['version'], APP_VERSION)
            status, headers, body = self._get(
                f'/api/og-image?from={self.from_id}'
                f'&to={self.to_id}&mode=short')
            self.assertEqual(status, 200)
            self._assert_png(headers, body)
            cookie = self._app_cookie()
            status, _headers, _body = self._get(
                '/_app/version', {'Cookie': cookie})
            self.assertEqual(status, 200)
        finally:
            handler_mod.PUBLIC_API_ENABLED = original

    def test_env_probes_return_404(self):
        for path in ('/.env', '/api/.env', '/.git/config'):
            with self.assertRaises(urllib.error.HTTPError) as cm:
                self._get(path)
            self.assertEqual(cm.exception.code, 404)
            cm.exception.read()

    def test_pwa_manifest_and_icons(self):
        status, headers, body = self._get('/manifest.webmanifest')
        self.assertEqual(status, 200)
        self.assertIn('application/manifest+json',
                      headers.get('Content-Type', ''))
        self.assertIn(b'icon-512.png', body)
        for icon in ('/icon-192.png', '/icon-512.png'):
            status, headers, _body = self._get(icon)
            self.assertEqual(status, 200)
            self.assertEqual(headers.get('Content-Type'), 'image/png')

    def test_index_loads_minified_assets(self):
        _status, _headers, body = self._get('/')
        text = body.decode('utf-8')
        self.assertIn('app.min.js', text)
        self.assertIn('js/route.min.js', text)
        self.assertIn('style.min.css', text)

    def test_classify_bot_labels(self):
        from server.handler import _classify_bot
        self.assertEqual(
            _classify_bot('Mozilla/5.0 (compatible; Googlebot/2.1)'),
            'Googlebot')
        self.assertEqual(
            _classify_bot('facebookexternalhit/1.1'), 'Facebook')
        self.assertEqual(
            _classify_bot('Mozilla/5.0 (compatible; bingbot/2.0)'),
            'Bingbot')
        self.assertEqual(
            _classify_bot('SomeCustomCrawler/1.0'), 'Inny bot')
        self.assertIsNone(
            _classify_bot('Mozilla/5.0 (Windows NT 10.0) Chrome/131 Safari/537.36'))

    def test_crawler_meta_points_to_png(self):
        status, _, body = self._get(
            f'/?from={self.from_id}&to={self.to_id}&mode=cheap',
            {'User-Agent': 'facebookexternalhit/1.1'})
        self.assertEqual(status, 200)
        text = body.decode('utf-8')
        self.assertIn('property="og:image" content="https://zaileprzeja.de/api/og-image?', text)
        self.assertIn('property="og:image:type" content="image/png"', text)
        self.assertIn('&amp;v=' + APP_VERSION, text)
        self.assertIn('property="og:image:alt"', text)
        self.assertIn('name="twitter:image:alt"', text)

    # ------------------------------------------------------------
    # Route API
    # ------------------------------------------------------------
    def test_find_route_returns_three_variants(self):
        """The API exposes cheap, convenient and short variants.
        Cheap/convenient are exact; a timed-out mode is null."""
        status, _, body = self._get(
            f'/api/find-route?from={self.from_id}&to={self.to_id}')
        self.assertEqual(status, 200)
        result = json.loads(body)
        self.assertIn('convenient', result)
        self.assertIn('cheap', result)
        self.assertIn('short', result)
        self.assertIsNotNone(result['short'])
        if result['short'] is not None:
            self.assertIn('segments', result['short'])
            self.assertIn('cost_regular', result['short'])
            self.assertGreater(len(result['short']['segments']), 0)
            self.assertGreater(result['short']['total_distance'], 0)

    def test_cached_route_skips_pathfinding_executor(self):
        """A warm pair must not queue a no-op job behind a cold search."""
        from server import handler as handler_mod

        # setUpClass already computed this pair; the request must come from
        # the cache even when the executor is unavailable.
        def fail(*_args, **_kwargs):
            raise AssertionError('pathfinding executor used for cached route')

        original = handler_mod.run_pathfinding_with_timeout
        handler_mod.run_pathfinding_with_timeout = fail
        try:
            status, _, body = self._get(
                f'/api/find-route?from={self.from_id}&to={self.to_id}')
        finally:
            handler_mod.run_pathfinding_with_timeout = original
        self.assertEqual(status, 200)
        result = json.loads(body)
        self.assertIn('cheap', result)
        self.assertIn('convenient', result)
        self.assertIn('short', result)

    def test_route_json_cache_skips_hydration(self):
        """A repeated route serves the stored bytes, not a fresh hydration."""
        from server import handler as handler_mod

        # Warm the serialized response cache for this pair.
        self._get(f'/api/find-route?from={self.from_id}&to={self.to_id}')

        def fail(*_args, **_kwargs):
            raise AssertionError('route cache hydrated for a cached response')

        original_pair = handler_mod.pathfinding.get_cached_route_pair
        original_runner = handler_mod.run_pathfinding_with_timeout
        original_short = handler_mod.pathfinding.get_short_route
        handler_mod.pathfinding.get_cached_route_pair = fail
        handler_mod.run_pathfinding_with_timeout = fail
        handler_mod.pathfinding.get_short_route = fail
        try:
            status, _, body = self._get(
                f'/api/find-route?from={self.from_id}&to={self.to_id}')
        finally:
            handler_mod.pathfinding.get_cached_route_pair = original_pair
            handler_mod.run_pathfinding_with_timeout = original_runner
            handler_mod.pathfinding.get_short_route = original_short
        self.assertEqual(status, 200)
        result = json.loads(body)
        self.assertIn('cheap', result)
        self.assertIn('convenient', result)
        self.assertIn('short', result)

    def test_warm_pair_without_serialized_cache_gets_short(self):
        """A pair hydrated from the route cache must still grow the short
        variant, and a repeat request must then serve it from the bytes."""
        from server import handler as handler_mod

        key = handler_mod._route_json_key(self.from_id, self.to_id)
        with handler_mod._route_json_lock:
            handler_mod._route_json_cache.pop(key, None)

        status, _, body = self._get(
            f'/api/find-route?from={self.from_id}&to={self.to_id}')
        self.assertEqual(status, 200)
        result = json.loads(body)
        self.assertIn('cheap', result)
        self.assertIn('convenient', result)
        self.assertIn('short', result)
        self.assertIsNotNone(result['short'])

        cached = handler_mod._route_json_get(self.from_id, self.to_id)
        self.assertIsNotNone(cached)
        self.assertIn(b'"short"', cached[0])

    def test_short_failure_is_not_serialized_into_cache(self):
        """A transiently missing short variant must not be baked into the
        warm response cache; the next request retries it."""
        from server import handler as handler_mod

        key = handler_mod._route_json_key(self.from_id, self.to_id)
        with handler_mod._route_json_lock:
            handler_mod._route_json_cache.pop(key, None)
        original_short = handler_mod.pathfinding.get_short_route
        handler_mod.pathfinding.get_short_route = lambda *_a: (None, 'Timeout')
        try:
            status, _, body = self._get(
                f'/api/find-route?from={self.from_id}&to={self.to_id}')
        finally:
            handler_mod.pathfinding.get_short_route = original_short
        self.assertEqual(status, 200)
        self.assertIsNone(json.loads(body)['short'])
        self.assertIsNone(handler_mod._route_json_get(self.from_id, self.to_id))

    def test_find_route_cheap_not_more_expensive(self):
        """Exactness invariant: when both exact searches complete, the cheap
        fare can never exceed the convenient route's fare."""
        status, _, body = self._get(
            f'/api/find-route?from={self.from_id}&to={self.to_id}')
        result = json.loads(body)
        if result.get('cheap') is not None and result.get('convenient') is not None:
            self.assertLessEqual(result['cheap']['cost_regular'],
                                 result['convenient']['cost_regular'])

    def test_find_route_has_no_hypothetical_b(self):
        """The app serves only the official first-phase model: no B fares
        and no whole-journey straight-line distance in the payload."""
        status, _, body = self._get(
            f'/api/find-route?from={self.from_id}&to={self.to_id}')
        result = json.loads(body)
        route = result.get('cheap') or result.get('convenient')
        self.assertIsNotNone(route)
        self.assertNotIn('cost_b_regular', route)
        self.assertNotIn('cost_b_reduced', route)
        self.assertNotIn('journey_distance', route)
        self.assertIn('total_billed_distance', route)
        self.assertIn('cost_regular', route)
        self.assertIn('cost_reduced', route)

    def test_og_image_cheap_mode(self):
        """OG image accepts the cheap mode."""
        status, headers, body = self._get(
            f'/api/og-image?from={self.from_id}&to={self.to_id}&mode=cheap')
        self.assertEqual(status, 200)
        self._assert_png(headers, body)

    def test_route_path_carries_group_id(self):
        """Regression: frontend dimming needs group_id on path stops."""
        status, _, body = self._get(
            f'/api/find-route?from={self.from_id}&to={self.to_id}')
        result = json.loads(body)
        route = result.get('convenient') or result.get('cheap')
        self.assertIsNotNone(route)
        path = route['path']
        self.assertGreater(len(path), 0)
        self.assertIn('group_id', path[0])
        self.assertTrue(path[0]['group_id'].startswith('group_'))

    def test_badge_version_shields_contract(self):
        """Endpoint badge dla shields.io: poprawny kontrakt JSON i wersja
        zgodna z APP_VERSION (badge w README czyta go dynamicznie)."""
        from server.config import APP_VERSION as _AV
        status, _, body = self._get('/api/badge/version')
        self.assertEqual(status, 200)
        result = json.loads(body)
        self.assertEqual(result['schemaVersion'], 1)
        self.assertEqual(result['label'], 'wersja')
        self.assertEqual(result['message'], _AV)
        self.assertIn('color', result)

    def test_find_route_busy_shed_503(self):
        """Peak shedding: when the search queue is full, find-route answers
        503 + Retry-After immediately instead of sitting 30s for a timeout.
        The frontend retries 503s automatically."""
        import time as _time
        from server import handler as handler_mod

        # Fill the executor (2 workers) and its queue beyond the shed
        # threshold: 4 event-gated tasks = 2 running + 2 waiting.
        release = threading.Event()
        blockers = [handler_mod._pathfinding_executor.submit(
            release.wait, 5) for _ in range(4)]
        # This test is about the cold-request path; keep both cache shortcuts
        # from answering before the shed check runs.
        original_cached = handler_mod.pathfinding.get_cached_route_pair
        original_json_get = handler_mod._route_json_get
        handler_mod.pathfinding.get_cached_route_pair = lambda *_a: None
        handler_mod._route_json_get = lambda *_a: None
        # wait until the executor queue actually reaches the shed threshold
        shed_deadline = _time.monotonic() + 5
        while _time.monotonic() < shed_deadline:
            if handler_mod._pathfinding_executor._work_queue.qsize() \
                    >= handler_mod.PATHFINDING_QUEUE_SHED:
                break
            _time.sleep(0.05)
        try:
            t0 = _time.monotonic()
            try:
                status, _, body = self._get(
                    f'/api/find-route?from={self.from_id}&to={self.to_id}')
            except urllib.error.HTTPError as e:
                status, body = e.code, e.read()
            dt = _time.monotonic() - t0
            self.assertEqual(status, 503)
            self.assertLess(dt, 10, 'shed request should fail fast')
            result = json.loads(body)
            self.assertIn('error', result)
            self.assertIn('przeciążony', result['error'])
        finally:
            handler_mod.pathfinding.get_cached_route_pair = original_cached
            handler_mod._route_json_get = original_json_get
            release.set()
            # wait for every blocker to actually finish — later tests must
            # start from a completely idle executor
            for b in blockers:
                b.result(timeout=6)

    def test_find_route_invalid_group(self):
        try:
            status, _, body = self._get(
                '/api/find-route?from=group_999999&to=group_1')
        except urllib.error.HTTPError as e:
            status = e.code
            body = e.read()
        self.assertEqual(status, 400)
        result = json.loads(body)
        self.assertIn('error', result)

    # ------------------------------------------------------------
    # Cost API
    # ------------------------------------------------------------
    def test_cost_api(self):
        status, _, body = self._get('/api/cost?distance=4')
        self.assertEqual(status, 200)
        result = json.loads(body)
        self.assertEqual(result['cost_regular'], 4.5)
        self.assertEqual(result['cost_reduced'], 2.25)

    def test_cost_api_invalid(self):
        """Invalid input is rejected with HTTP 400 (not a silent 200)."""
        req = urllib.request.Request(self.base + '/api/cost?distance=abc')
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                status, body = resp.status, resp.read()
        except urllib.error.HTTPError as e:
            status, body = e.code, e.read()
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body).get('error'), 'Invalid distance parameter')

    def test_unknown_endpoint_404(self):
        req = urllib.request.Request(self.base + '/api/nope')
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                status = resp.status
        except urllib.error.HTTPError as e:
            status = e.code
        self.assertEqual(status, 404)

    def test_index_html_nonces_all_script_tags(self):
        """Every external <script> in index.html carries the CSP nonce."""
        _, headers, body = self._get('/index.html')
        html_text = body.decode('utf-8')
        nonce_match = re.search(r'nonce-([A-Za-z0-9_-]+)',
                                headers.get('Content-Security-Policy', ''))
        self.assertIsNotNone(nonce_match, 'CSP header missing nonce')
        nonce = nonce_match.group(1)
        for m in re.finditer(r'<script\b[^>]*src=[^>]*>', html_text):
            self.assertIn(f'nonce="{nonce}"', m.group(0),
                          f'script tag without nonce: {m.group(0)}')

    # ------------------------------------------------------------
    # Compression and caching
    # ------------------------------------------------------------
    def test_gzip_with_vary(self):
        status, headers, body = self._get(
            '/api/stops', headers={'Accept-Encoding': 'gzip'})
        self.assertEqual(status, 200)
        self.assertEqual(headers.get('Content-Encoding'), 'gzip')
        self.assertEqual(headers.get('Vary'), 'Accept-Encoding')
        stops = json.loads(gzip.decompress(body))
        self.assertIsInstance(stops, list)
        self.assertGreater(len(stops), 1000)

    # ------------------------------------------------------------
    # Rate limiting vs cheap endpoints (the "blank map" bug)
    # ------------------------------------------------------------
    def test_cheap_endpoints_not_rate_limited(self):
        """Regression: a burst on /api/stops used to 429 and the frontend
        silently rendered no stops. Cheap endpoints must not be limited."""
        statuses = []
        for _ in range(35):
            try:
                status, _, _ = self._get('/api/stops')
            except urllib.error.HTTPError as e:
                status = e.code
            statuses.append(status)
        self.assertTrue(all(s == 200 for s in statuses),
                        f'cheap endpoint was rate limited: {statuses}')

    def test_health(self):
        status, _, body = self._get('/api/health')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {'status': 'ok'})

    def test_status_reports_metrics(self):
        """/api/status exposes version, uptime, and cache info — but no host internals."""
        status, _, body = self._get('/api/status')
        self.assertEqual(status, 200)
        s = json.loads(body)
        self.assertEqual(s['version'], APP_VERSION)
        self.assertIn('uptime_seconds', s)
        self.assertIn('active_requests', s)
        self.assertIn('find_cache', s)
        self.assertIn('route_entries', s['find_cache'])
        self.assertIn('cheap', s)
        self.assertIn('searches', s['cheap'])
        # Host internals must NOT be exposed (see test_security.py)
        for forbidden in ('load_avg', 'counters'):
            self.assertNotIn(forbidden, s)


if __name__ == '__main__':
    unittest.main()
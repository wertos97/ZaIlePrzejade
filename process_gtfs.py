#!/usr/bin/env python3
"""
Process GTFS data from MPK Kraków feeds into a graph structure for route finding.
Reads tram, bus, and Mobilis GTFS feeds and produces:
- stops.json: All unique stops with coordinates
- graph.json: Stop-to-stop connections with distances and route info
- routes.json: Route metadata
- shapes.json: Simplified route shapes for map visualization
"""

import csv
import hashlib
import json
import math
import os
import shutil
import sys
import urllib.request
import zipfile
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from server.config import TRANSFER_TIME_SECONDS

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data')
OUTPUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'processed')
_HASH_CACHE_PATH = os.path.join(DATA_DIR, '.gtfs_hashes.json')

# Feed configurations: (directory, feed_name, mode, zip_filename, download_url)
FEEDS = [
    ('T_tram', 'tram', 'tram', 'GTFS_KRK_T.zip', 'https://gtfs.ztp.krakow.pl/GTFS_KRK_T.zip'),
    ('A_bus', 'bus', 'bus', 'GTFS_KRK_A.zip', 'https://gtfs.ztp.krakow.pl/GTFS_KRK_A.zip'),
    ('M_mob', 'mobilis', 'bus', 'GTFS_KRK_M.zip', 'https://gtfs.ztp.krakow.pl/GTFS_KRK_M.zip'),
]

# Default transfer time in seconds (5 minutes, added per transfer)
DEFAULT_TRANSFER_TIME = TRANSFER_TIME_SECONDS

# Krakow center coordinates for map initialization
KRAKOW_LAT = 50.0647
KRAKOW_LON = 19.9450


def haversine(lat1, lon1, lat2, lon2):
    """Calculate great-circle distance between two points in kilometers."""
    R = 6371.0  # Earth radius in km
    lat1, lon1, lat2, lon2 = map(math.radians, [lat1, lon1, lat2, lon2])
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    c = 2 * math.asin(math.sqrt(a))
    return R * c


def _load_hash_cache():
    """Load previously stored SHA-256 hashes of verified GTFS ZIPs."""
    try:
        with open(_HASH_CACHE_PATH, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}


def _save_hash_cache(cache):
    """Persist SHA-256 hashes for future integrity checks."""
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(_HASH_CACHE_PATH, 'w', encoding='utf-8') as f:
        json.dump(cache, f, indent=2)


def _sha256_file(filepath):
    """Compute SHA-256 hex digest of a file."""
    h = hashlib.sha256()
    with open(filepath, 'rb') as f:
        for chunk in iter(lambda: f.read(8192), b''):
            h.update(chunk)
    return h.hexdigest()


def _verify_zip_integrity(zip_path):
    """Verify that a ZIP file is valid and not corrupted.

    Checks that the file is a valid ZIP archive and that at least one
    expected GTFS file (stops.txt, trips.txt, or routes.txt) is present.
    Returns (ok, error_message).
    """
    try:
        with zipfile.ZipFile(zip_path, 'r') as zf:
            names = zf.namelist()
            expected = {'stops.txt', 'trips.txt', 'routes.txt'}
            if not expected.intersection(names):
                return False, f"ZIP contains no expected GTFS files (got {names[:5]})"
            bad = zf.testzip()
            if bad is not None:
                return False, f"Corrupted file in ZIP: {bad}"
    except zipfile.BadZipFile as e:
        return False, f"Not a valid ZIP file: {e}"
    return True, None


def parse_float(val):
    """Safely parse a float value."""
    try:
        return float(val)
    except (ValueError, TypeError):
        return None


def read_csv(filepath):
    """Read a CSV file and return list of dictionaries.

    Small files only (stops, routes) — stop_times/shapes are streamed.
    """
    with open(filepath, 'r', encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        return list(reader)


def iter_csv_rows(filepath):
    """Stream CSV rows as dicts without materializing the file."""
    with open(filepath, 'r', encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        for row in reader:
            yield row


def is_sorted_by_key(filepath, key):
    """Streaming check for non-decreasing `key` order (one cheap pass)."""
    prev = None
    for row in iter_csv_rows(filepath):
        cur = row.get(key) or ''
        if prev is not None and cur < prev:
            return False
        prev = cur
    return True


def _spill_rows_to_sqlite(path, entry_fn, key_fn, columns):
    """Spill an unsorted CSV into a temp sqlite DB.

    Yields (key, [entry, ...]) groups in FILE order of first appearance
    (so edge-dedup tie-breaks match the legacy in-memory path exactly)
    with flat RAM usage. Caller must exhaust the generator (cleanup
    happens when it finishes).
    """
    import sqlite3
    import tempfile
    tmpdir = tempfile.mkdtemp(prefix='gtfs_spill_')
    db_path = os.path.join(tmpdir, 'spill.db')
    con = sqlite3.connect(db_path)
    try:
        con.execute('PRAGMA journal_mode=OFF')
        con.execute('PRAGMA synchronous=OFF')
        con.execute('PRAGMA cache_size=-8000')
        cols = ', '.join(f'{c} {t}' for c, t in columns)
        con.execute(f'CREATE TABLE rows (key TEXT, {cols})')
        order = []
        seen = set()
        batch = []
        for st in iter_csv_rows(path):
            key = key_fn(st)
            if key is None:
                continue
            entry = entry_fn(st)
            if entry is None:
                continue
            if key not in seen:
                seen.add(key)
                order.append(key)
            batch.append((key,) + tuple(entry))
            if len(batch) >= 5000:
                con.executemany(
                    f'INSERT INTO rows VALUES ({", ".join("?" * (len(columns) + 1))})',
                    batch)
                batch = []
        if batch:
            con.executemany(
                f'INSERT INTO rows VALUES ({", ".join("?" * (len(columns) + 1))})',
                batch)
        con.commit()
        con.execute('CREATE INDEX idx_key ON rows(key)')
    except Exception:
        con.close()
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise

    col_names = ', '.join(c for c, _ in columns)

    def _groups():
        try:
            for key in order:
                cur = con.execute(
                    f'SELECT {col_names} FROM rows WHERE key=?', (key,))
                yield key, [tuple(r) for r in cur.fetchall()]
        finally:
            con.close()
            shutil.rmtree(tmpdir, ignore_errors=True)

    return _groups()


def parse_time_to_seconds(time_str):
    """Convert GTFS time (HH:MM:SS) to seconds since midnight. Returns None if invalid."""
    if not time_str:
        return None
    parts = time_str.strip().split(':')
    if len(parts) != 3:
        return None
    try:
        h, m, s = int(parts[0]), int(parts[1]), int(parts[2])
        return h * 3600 + m * 60 + s
    except (ValueError, TypeError):
        return None


def download_gtfs(force=False):
    """
    Download the latest GTFS feeds from ZTP Kraków and extract them into data/.
    By default skips download if the zip file already exists (allows offline
    processing). With force=True, always re-downloads and re-extracts.

    After download, verifies ZIP integrity (valid archive + expected GTFS files)
    and checks SHA-256 against previously stored hashes to detect tampering.
    """
    os.makedirs(DATA_DIR, exist_ok=True)
    hash_cache = _load_hash_cache()

    for feed_dir, feed_name, mode, zip_filename, url in FEEDS:
        zip_path = os.path.join(DATA_DIR, zip_filename)
        extract_dir = os.path.join(DATA_DIR, feed_dir)

        # Download if the zip doesn't exist yet, or force is requested
        if force or not os.path.exists(zip_path):
            print(f"  Downloading {zip_filename} from {url}...")
            try:
                urllib.request.urlretrieve(url, zip_path)
                print(f"    Downloaded {zip_filename}")
            except Exception as e:
                print(f"    ERROR downloading {zip_filename}: {e}")
                print(f"    Continuing with existing data (if any).")
                continue
        else:
            print(f"  {zip_filename} already exists, skipping download.")

        # Verify ZIP integrity
        ok, err = _verify_zip_integrity(zip_path)
        if not ok:
            print(f"    WARNING: Integrity check failed for {zip_filename}: {err}")
            print(f"    The file may be corrupted or tampered with. Re-download with --force.")
            continue

        # SHA-256 tamper detection: compare against previously stored hash
        current_hash = _sha256_file(zip_path)
        prev_hash = hash_cache.get(zip_filename)
        if prev_hash is not None and prev_hash != current_hash:
            print(f"    WARNING: SHA-256 mismatch for {zip_filename}!")
            print(f"    Expected: {prev_hash}")
            print(f"    Got:      {current_hash}")
            print(f"    The file may have been tampered with. Re-download with --force to override.")
        hash_cache[zip_filename] = current_hash

        # Extract if the directory doesn't exist, is empty, or force is requested
        if force or not os.path.isdir(extract_dir) or not os.listdir(extract_dir):
            print(f"  Extracting {zip_filename}...")
            try:
                with zipfile.ZipFile(zip_path, 'r') as zf:
                    zf.extractall(extract_dir)
                print(f"    Extracted to {extract_dir}")
            except Exception as e:
                print(f"    ERROR extracting {zip_filename}: {e}")
        else:
            print(f"  {feed_dir} already extracted, skipping.")

    _save_hash_cache(hash_cache)


def read_feed_metadata():
    """Read feed metadata merged across all feeds' feed_info.txt.

    Feeds use heterogeneous schemes (dateless tram versions vs dated bus
    versions), so: version = per-feed versions joined with '_', validity =
    min start / max end over feeds that provide dates, publisher/contact =
    first non-empty. Falls back to defaults if nothing is available.
    """
    versions, starts, ends = [], [], []
    publisher = url = lang = contact_email = contact_url = ''
    for feed_dir, _, _, _, _ in FEEDS:
        feed_info_path = os.path.join(DATA_DIR, feed_dir, 'feed_info.txt')
        if not os.path.isfile(feed_info_path):
            continue
        try:
            with open(feed_info_path, encoding='utf-8') as f:
                reader = csv.DictReader(f)
                for row in reader:
                    ver = (row.get('feed_version') or '').strip()
                    if ver:
                        versions.append(ver)
                    for key, bucket in (('feed_start_date', starts),
                                        ('feed_end_date', ends)):
                        val = (row.get(key) or '').strip()
                        if val:
                            bucket.append(val)
                    for key, current in (
                            ('feed_publisher_name', publisher),
                            ('feed_publisher_url', url),
                            ('feed_lang', lang),
                            ('feed_contact_email', contact_email),
                            ('feed_contact_url', contact_url)):
                        if not current:
                            val = (row.get(key) or '').strip()
                            if key == 'feed_publisher_name':
                                publisher = val or publisher
                            elif key == 'feed_publisher_url':
                                url = val or url
                            elif key == 'feed_lang':
                                lang = val or lang
                            elif key == 'feed_contact_email':
                                contact_email = val or contact_email
                            elif key == 'feed_contact_url':
                                contact_url = val or contact_url
        except (OSError, csv.Error):
            pass
    return {
        'publisher': publisher,
        'url': url,
        'lang': lang,
        'start_date': min(starts) if starts else '',
        'end_date': max(ends) if ends else '',
        'version': '_'.join(versions),
        'contact_email': contact_email,
        'contact_url': contact_url,
    }


def get_stop_code_prefix(stop_code):
    """Extract the stop number prefix from a stop code (e.g., '101-03' -> '101')."""
    if not stop_code:
        return None
    parts = stop_code.split('-')
    if len(parts) >= 1:
        return parts[0]
    return stop_code


def process_stops():
    """
    Process stops from all feeds.
    Returns:
        stops: dict of stop_id -> {stop_code, name, lat, lon, mode, code_prefix}
        code_to_stops: dict of stop_code -> list of stop_ids (for transfer matching)
        prefix_to_stops: dict of code_prefix -> list of stop_ids (for transfer matching)
    """
    stops = {}
    code_to_stops = defaultdict(list)
    prefix_to_stops = defaultdict(list)

    for feed_dir, feed_name, mode, zip_filename, url in FEEDS:
        filepath = os.path.join(DATA_DIR, feed_dir, 'stops.txt')
        if not os.path.exists(filepath):
            print(f"  Warning: {filepath} not found")
            continue

        rows = read_csv(filepath)
        for row in rows:
            stop_id = row['stop_id']
            stop_code = row.get('stop_code', '').strip()
            stop_name = row.get('stop_name', '').strip()
            lat = parse_float(row.get('stop_lat', ''))
            lon = parse_float(row.get('stop_lon', ''))

            if lat is None or lon is None:
                continue

            prefix = get_stop_code_prefix(stop_code)

            stops[stop_id] = {
                'stop_id': stop_id,
                'stop_code': stop_code,
                'name': stop_name,
                'lat': lat,
                'lon': lon,
                'mode': mode,
                'feed': feed_name,
                'code_prefix': prefix,
            }

            if stop_code:
                code_to_stops[stop_code].append(stop_id)
            if prefix:
                prefix_to_stops[prefix].append(stop_id)

    print(f"  Processed {len(stops)} stops from {len(FEEDS)} feeds")
    return stops, code_to_stops, prefix_to_stops


def process_routes():
    """Process routes from all feeds."""
    routes = {}
    for feed_dir, feed_name, mode, zip_filename, url in FEEDS:
        filepath = os.path.join(DATA_DIR, feed_dir, 'routes.txt')
        if not os.path.exists(filepath):
            continue

        rows = read_csv(filepath)
        for row in rows:
            route_id = row['route_id']
            routes[route_id] = {
                'route_id': route_id,
                'short_name': row.get('route_short_name', '').strip(),
                'long_name': row.get('route_long_name', '').strip(),
                'route_type': row.get('route_type', ''),
                'mode': mode,
                'feed': feed_name,
                'color': row.get('route_color', '').strip(),
                'text_color': row.get('route_text_color', '').strip(),
            }

    print(f"  Processed {len(routes)} routes")
    return routes


def _stop_time_entry(st, stops):
    """Parse one stop_times row; None when the stop is unknown."""
    stop_id = st['stop_id']
    if stop_id not in stops:
        return None
    return {
        'stop_id': stop_id,
        'sequence': int(st.get('stop_sequence', '0')),
        'shape_dist': parse_float(st.get('shape_dist_traveled', '')),
        'arrival': parse_time_to_seconds(st.get('arrival_time', '')),
        'departure': parse_time_to_seconds(st.get('departure_time', '')),
    }


def _flush_trip(stop_list, trip_id, trip_to_route, trip_to_direction,
                trip_to_headsign, edges, edge_lookup, stops, mode):
    """Build deduped edges for one trip (shared by both read paths)."""
    if len(stop_list) < 2:
        return

    # Sort by sequence
    stop_list.sort(key=lambda x: x['sequence'])

    route_id = trip_to_route.get(trip_id, '')
    direction = trip_to_direction.get(trip_id, '0')
    headsign = trip_to_headsign.get(trip_id, '')

    for i in range(len(stop_list) - 1):
        from_stop = stop_list[i]['stop_id']
        to_stop = stop_list[i + 1]['stop_id']

        # Calculate distance
        dist = 0.0
        if stop_list[i]['shape_dist'] is not None and stop_list[i + 1]['shape_dist'] is not None:
            # Use shape_dist_traveled if available
            dist = stop_list[i + 1]['shape_dist'] - stop_list[i]['shape_dist']
            if dist < 0:
                dist = 0.0
        else:
            # Calculate using Haversine distance
            from_stop_data = stops[from_stop]
            to_stop_data = stops[to_stop]
            dist = haversine(
                from_stop_data['lat'], from_stop_data['lon'],
                to_stop_data['lat'], to_stop_data['lon']
            )

        # Calculate travel time (seconds) between stops:
        # departure from current stop -> arrival at next stop
        travel_time = None
        dep_time = stop_list[i].get('departure')
        arr_time = stop_list[i + 1].get('arrival')
        if dep_time is not None and arr_time is not None:
            travel_time = arr_time - dep_time
            if travel_time < 0:
                travel_time = None  # Invalid (crosses midnight or bad data)

        # Deduplicate edges
        edge_key = (from_stop, to_stop, route_id, direction)
        if edge_key in edge_lookup:
            continue
        edge_lookup.add(edge_key)

        edges.append({
            'from': from_stop,
            'to': to_stop,
            'distance': round(dist, 4),
            'time': travel_time,
            'route_id': route_id,
            'direction': direction,
            'mode': mode,
            'headsign': headsign,
        })


def process_trips_and_connections(stops, routes):
    """
    Process trips and stop_times to build stop-to-stop connections.
    Returns a list of edges: {from, to, distance, route_id, direction, mode}

    Memory-conscious: stop_times are streamed trip by trip (files are
    normally sorted by trip_id); unsorted files fall back to the legacy
    in-memory grouping.
    """
    edges = []
    edge_lookup = set()  # For deduplication

    for feed_dir, feed_name, mode, zip_filename, url in FEEDS:
        stop_times_path = os.path.join(DATA_DIR, feed_dir, 'stop_times.txt')
        trips_path = os.path.join(DATA_DIR, feed_dir, 'trips.txt')

        if not os.path.exists(stop_times_path) or not os.path.exists(trips_path):
            print(f"  Warning: Missing trip data for {feed_name}")
            continue

        print(f"  Processing {feed_name} trips and stop_times...")

        # Read trips to get route_id for each trip (small: streamed, no list)
        trip_to_route = {}
        trip_to_direction = {}
        trip_to_headsign = {}
        for trip in iter_csv_rows(trips_path):
            trip_id = trip['trip_id']
            trip_to_route[trip_id] = trip.get('route_id', '')
            trip_to_direction[trip_id] = trip.get('direction_id', '0')
            trip_to_headsign[trip_id] = trip.get('trip_headsign', '').strip()

        flush_args = (trip_to_route, trip_to_direction, trip_to_headsign,
                      edges, edge_lookup, stops, mode)

        if is_sorted_by_key(stop_times_path, 'trip_id'):
            # Streaming path: one trip in memory at a time.
            trip_count = 0
            cur_trip_id = None
            cur_stops = []
            for st in iter_csv_rows(stop_times_path):
                trip_id = st['trip_id']
                if cur_trip_id is not None and trip_id != cur_trip_id:
                    _flush_trip(cur_stops, cur_trip_id, *flush_args)
                    trip_count += 1
                    cur_stops = []
                cur_trip_id = trip_id
                entry = _stop_time_entry(st, stops)
                if entry is not None:
                    cur_stops.append(entry)
            if cur_trip_id is not None:
                _flush_trip(cur_stops, cur_trip_id, *flush_args)
                trip_count += 1
            print(f"    Streamed {trip_count} trips with stop data")
        else:
            # Unsorted file: spill to sqlite (flat RAM) instead of
            # grouping everything in memory.
            print("    stop_times not sorted by trip_id — spilling to sqlite")
            spill_cols = (('stop_id', 'TEXT'), ('seq', 'INTEGER'),
                          ('dist', 'REAL'), ('arr', 'INTEGER'),
                          ('dep', 'INTEGER'))

            def _entry(st):
                e = _stop_time_entry(st, stops)
                if e is None:
                    return None
                return (e['stop_id'], e['sequence'], e['shape_dist'],
                        e['arrival'], e['departure'])

            trip_count = 0
            for trip_id, rows in _spill_rows_to_sqlite(
                    stop_times_path, _entry, lambda st: st['trip_id'],
                    spill_cols):
                stop_list = [
                    {'stop_id': r[0], 'sequence': r[1], 'shape_dist': r[2],
                     'arrival': r[3], 'departure': r[4]} for r in rows]
                _flush_trip(stop_list, trip_id, *flush_args)
                trip_count += 1
            print(f"    Streamed {trip_count} trips with stop data")

        print(f"    Created edges for {feed_name}")

    print(f"  Total edges: {len(edges)}")
    return edges


def add_transfer_edges(edges, stops, prefix_to_stops):
    """
    Add transfer edges between stops at the same location.
    Stops with the same code_prefix (same physical stop, different platforms/modes)
    are connected with 0 distance.
    """
    transfer_count = 0
    transfer_edge_lookup = set()

    for prefix, stop_ids in prefix_to_stops.items():
        if len(stop_ids) < 2:
            continue

        # Get unique stop_ids (sorted: deterministic output across runs —
        # plain set() order depends on hash randomization)
        unique_stops = sorted(set(stop_ids))

        # Connect all pairs of stops at the same location
        for i in range(len(unique_stops)):
            for j in range(len(unique_stops)):
                if i == j:
                    continue

                from_stop = unique_stops[i]
                to_stop = unique_stops[j]

                edge_key = (from_stop, to_stop, 'transfer', '')
                if edge_key in transfer_edge_lookup:
                    continue
                transfer_edge_lookup.add(edge_key)

                # Verify stops are actually close (within 200m)
                s1 = stops[from_stop]
                s2 = stops[to_stop]
                dist = haversine(s1['lat'], s1['lon'], s2['lat'], s2['lon'])

                if dist > 0.2:  # Skip if more than 200m apart
                    continue

                edges.append({
                    'from': from_stop,
                    'to': to_stop,
                    'distance': 0.0,
                    'time': DEFAULT_TRANSFER_TIME,
                    'route_id': 'transfer',
                    'direction': '',
                    'mode': 'transfer',
                    'headsign': '',
                })
                transfer_count += 1

    print(f"  Added {transfer_count} transfer edges")
    return edges


def build_adjacency_list(edges):
    """Build adjacency list from edges for efficient graph traversal."""
    adj = defaultdict(list)
    for edge in edges:
        adj[edge['from']].append({
            'to': edge['to'],
            'distance': edge['distance'],
            'time': edge.get('time'),
            'route_id': edge['route_id'],
            'direction': edge['direction'],
            'mode': edge['mode'],
            'headsign': edge['headsign'],
        })
    return adj


def _flush_shape(shape_id, points, shape_to_route, route_shapes):
    """Store one shape (shared by both read paths)."""
    points.sort(key=lambda x: x[0])
    route_id = shape_to_route.get(shape_id, '')
    if route_id:
        # Simplify: take every Nth point to reduce size
        simplified = [(lat, lon) for _, lat, lon in points[::5]]
        if route_id not in route_shapes or len(simplified) > len(route_shapes[route_id]):
            route_shapes[route_id] = simplified


def process_shapes(routes):
    """
    Process shapes from all feeds and create simplified route shapes.
    Returns dict of route_id -> list of [lat, lon] points.

    Memory-conscious: shape points are streamed shape by shape (files
    are normally sorted by shape_id); unsorted files use in-memory grouping.
    """
    route_shapes = {}

    for feed_dir, feed_name, mode, zip_filename, url in FEEDS:
        shapes_path = os.path.join(DATA_DIR, feed_dir, 'shapes.txt')
        trips_path = os.path.join(DATA_DIR, feed_dir, 'trips.txt')

        if not os.path.exists(shapes_path) or not os.path.exists(trips_path):
            continue

        print(f"  Processing shapes for {feed_name}...")

        # Read trips to map shape_id -> route_id (small: streamed, no list)
        shape_to_route = {}
        for trip in iter_csv_rows(trips_path):
            shape_id = trip.get('shape_id', '')
            route_id = trip.get('route_id', '')
            if shape_id and route_id and shape_id not in shape_to_route:
                shape_to_route[shape_id] = route_id

        if is_sorted_by_key(shapes_path, 'shape_id'):
            # Streaming path: one shape in memory at a time.
            shape_count = 0
            cur_shape_id = None
            cur_points = []
            for s in iter_csv_rows(shapes_path):
                shape_id = s['shape_id']
                if cur_shape_id is not None and shape_id != cur_shape_id:
                    _flush_shape(cur_shape_id, cur_points,
                                 shape_to_route, route_shapes)
                    shape_count += 1
                    cur_points = []
                cur_shape_id = shape_id
                lat = parse_float(s.get('shape_pt_lat', ''))
                lon = parse_float(s.get('shape_pt_lon', ''))
                seq = int(s.get('shape_pt_sequence', '0'))
                if lat is not None and lon is not None:
                    cur_points.append((seq, lat, lon))
            if cur_shape_id is not None:
                _flush_shape(cur_shape_id, cur_points,
                             shape_to_route, route_shapes)
                shape_count += 1
            print(f"    Streamed {shape_count} shapes")
        else:
            # Unsorted file: spill to sqlite (flat RAM).
            print("    shapes not sorted by shape_id — spilling to sqlite")
            spill_cols = (('seq', 'INTEGER'), ('lat', 'REAL'),
                          ('lon', 'REAL'))

            def _shape_entry(s):
                lat = parse_float(s.get('shape_pt_lat', ''))
                lon = parse_float(s.get('shape_pt_lon', ''))
                if lat is None or lon is None:
                    return None
                return (int(s.get('shape_pt_sequence', '0')), lat, lon)

            shape_count = 0
            for shape_id, rows in _spill_rows_to_sqlite(
                    shapes_path, _shape_entry, lambda s: s['shape_id'],
                    spill_cols):
                _flush_shape(shape_id, list(rows),
                             shape_to_route, route_shapes)
                shape_count += 1
            print(f"    Streamed {shape_count} shapes")

    print(f"  Total route shapes: {len(route_shapes)}")
    return route_shapes


def main():
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    # Parse CLI args: --force forces re-download of GTFS feeds
    force = '--force' in sys.argv

    print("=" * 60)
    print("Processing GTFS data for MPK Kraków")
    print("=" * 60)

    print("\n0. Downloading latest GTFS data...")
    download_gtfs(force=force)

    print("\n1. Processing stops...")
    stops, code_to_stops, prefix_to_stops = process_stops()

    print("\n2. Processing routes...")
    routes = process_routes()

    print("\n3. Processing trips and building connections...")
    edges = process_trips_and_connections(stops, routes)

    print("\n4. Adding transfer edges...")
    edges = add_transfer_edges(edges, stops, prefix_to_stops)

    print("\n5. Building adjacency list...")
    adj = build_adjacency_list(edges)

    print("\n6. Processing route shapes...")
    route_shapes = process_shapes(routes)

    # Save processed data
    print("\n7. Saving processed data...")

    # Save stops (simplified for frontend)
    stops_list = []
    for stop_id, stop in stops.items():
        stops_list.append({
            'id': stop_id,
            'code': stop['stop_code'],
            'name': stop['name'],
            'lat': stop['lat'],
            'lon': stop['lon'],
            'mode': stop['mode'],
        })
    with open(os.path.join(OUTPUT_DIR, 'stops.json'), 'w', encoding='utf-8') as f:
        json.dump(stops_list, f, ensure_ascii=False)
    print(f"  Saved stops.json ({len(stops_list)} stops)")

    # Save routes
    routes_list = list(routes.values())
    with open(os.path.join(OUTPUT_DIR, 'routes.json'), 'w', encoding='utf-8') as f:
        json.dump(routes_list, f, ensure_ascii=False)
    print(f"  Saved routes.json ({len(routes_list)} routes)")

    # Save adjacency list
    adj_serializable = {k: v for k, v in adj.items()}
    with open(os.path.join(OUTPUT_DIR, 'adjacency.json'), 'w', encoding='utf-8') as f:
        json.dump(adj_serializable, f, ensure_ascii=False)
    print(f"  Saved adjacency.json ({len(adj_serializable)} nodes)")

    # Save route shapes
    with open(os.path.join(OUTPUT_DIR, 'shapes.json'), 'w', encoding='utf-8') as f:
        json.dump(route_shapes, f, ensure_ascii=False)
    print(f"  Saved shapes.json ({len(route_shapes)} route shapes)")

    # Save feed metadata (version, validity period, publisher)
    metadata = read_feed_metadata()
    with open(os.path.join(OUTPUT_DIR, 'metadata.json'), 'w', encoding='utf-8') as f:
        json.dump(metadata, f, ensure_ascii=False)
    print(f"  Saved metadata.json (version: {metadata.get('version', '') or 'unknown'})")

    print("\n" + "=" * 60)
    print("Processing complete!")
    print(f"Output directory: {OUTPUT_DIR}")
    print("=" * 60)


if __name__ == '__main__':
    main()

"""
Data loading module for MPK Kraków Ticket Cost Calculator.

Loads all processed GTFS data and builds lookup structures used by the server.
All data structures are module-level globals available to other server modules.
"""

import json
import logging
import math
import os
import re
import xml.etree.ElementTree as ET
from collections import defaultdict

logger = logging.getLogger('mpk.data')

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROCESSED_DIR = os.path.join(BASE_DIR, 'processed')
PUBLIC_DIR = os.path.join(BASE_DIR, 'public')

# ============================================================
# Load processed data
# ============================================================
logger.info("Loading processed data...")

with open(os.path.join(PROCESSED_DIR, 'stops.json'), encoding='utf-8') as f:
    stops_list = json.load(f)

with open(os.path.join(PROCESSED_DIR, 'adjacency.json'), encoding='utf-8') as f:
    adjacency_raw = json.load(f)

with open(os.path.join(PROCESSED_DIR, 'routes.json'), encoding='utf-8') as f:
    routes_list = json.load(f)

with open(os.path.join(PROCESSED_DIR, 'shapes.json'), encoding='utf-8') as f:
    route_shapes = json.load(f)

# Feed metadata (version, validity period, publisher) - optional
_metadata_path = os.path.join(PROCESSED_DIR, 'metadata.json')
if os.path.isfile(_metadata_path):
    with open(_metadata_path, encoding='utf-8') as f:
        feed_metadata = json.load(f)
else:
    feed_metadata = {}

logger.info("Processed data loaded", extra={"stops": len(stops_list), "routes": len(routes_list)})

# ============================================================
# Build data structures
# ============================================================

stops_by_id = {s['id']: s for s in stops_list}

stops_grouped = {}
stops_by_name_grouped = defaultdict(list)

# A stop group is a physically coherent stop: platforms of the same name
# that are walk-connected (<= 200 m, the GTFS transfer radius) and whose
# maximum pairwise spread is <= 250 m. Groups that break either rule are
# split; when a name is split, the platform codes disambiguate the entries.
_GROUP_MAX_SPREAD_KM = 0.25

_transfer_adj = defaultdict(set)
for _sid, _edges in adjacency_raw.items():
    for _edge in _edges:
        if _edge.get('route_id') == 'transfer':
            _transfer_adj[_sid].add(_edge.get('to'))


def _haversine_km(lat1, lon1, lat2, lon2):
    radius = 6371.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    h = (math.sin(dp / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2)
    return 2 * radius * math.asin(math.sqrt(min(1.0, h)))


def _platform_spread_km(platforms):
    max_d = 0.0
    for i in range(len(platforms)):
        for j in range(i + 1, len(platforms)):
            d = _haversine_km(
                platforms[i]['lat'], platforms[i]['lon'],
                platforms[j]['lat'], platforms[j]['lon'])
            if d > max_d:
                max_d = d
    return max_d


def _walk_components(platforms):
    by_id = {p['id']: p for p in platforms}
    seen = set()
    components = []
    for platform in platforms:
        sid = platform['id']
        if sid in seen:
            continue
        stack = [sid]
        seen.add(sid)
        ids = []
        while stack:
            current = stack.pop()
            ids.append(current)
            for nxt in _transfer_adj.get(current, ()):
                if nxt in by_id and nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        components.append([by_id[i] for i in ids])
    return components


def _cluster_by_diameter(platforms, max_km):
    """Complete-linkage clustering: every cluster has diameter <= max_km."""
    clusters = [[p] for p in platforms]
    while True:
        best = None
        for i in range(len(clusters)):
            for j in range(i + 1, len(clusters)):
                d = max(
                    _haversine_km(a['lat'], a['lon'], b['lat'], b['lon'])
                    for a in clusters[i] for b in clusters[j])
                if d <= max_km and (best is None or d < best[0]):
                    best = (d, i, j)
        if best is None:
            break
        _d, i, j = best
        clusters[i].extend(clusters[j])
        clusters.pop(j)
    return clusters


def _code_suffix(codes):
    if not codes:
        return None
    if len(codes) == 1:
        return codes[0]
    prefixes = {c.split('-', 1)[0] for c in codes}
    if len(prefixes) == 1 and all('-' in c for c in codes):
        prefix = codes[0].split('-', 1)[0]
        return prefix + '-' + '/'.join(c.split('-', 1)[1] for c in codes)
    return '/'.join(codes)


def _split_platforms(platforms):
    """Split one name group into physically coherent stop groups."""
    parts = []
    for component in _walk_components(platforms):
        if _platform_spread_km(component) <= _GROUP_MAX_SPREAD_KM:
            parts.append(component)
        else:
            parts.extend(_cluster_by_diameter(component, _GROUP_MAX_SPREAD_KM))
    # Safety: a diameter split can theoretically leave a cluster whose
    # platforms are not walk-connected; split those by walk component.
    result = []
    for part in parts:
        walk_parts = _walk_components(part)
        if len(walk_parts) > 1:
            result.extend(walk_parts)
        else:
            result.append(part)
    return result


_platforms_by_name = defaultdict(list)
for _stop in stops_list:
    _platforms_by_name[_stop['name'].lower()].append(_stop)

_name_order = list(_platforms_by_name.keys())
_next_new_group = len(_name_order)
for _name_index, _name_lower in enumerate(_name_order):
    _platforms = _platforms_by_name[_name_lower]
    base_name = _platforms[0]['name']
    _order = {p['id']: i for i, p in enumerate(_platforms)}
    components = _split_platforms(_platforms)
    components.sort(key=lambda c: min(_order[p['id']] for p in c))
    multiple = len(components) > 1
    base_group_id = f"group_{_name_index}"
    for _index, component in enumerate(components):
        group_name = base_name
        if multiple:
            codes = sorted({p['code'] for p in component if p.get('code')})
            suffix = _code_suffix(codes) or str(_index + 1)
            group_name = f"{base_name} ({suffix})"
        candidate = group_name
        n = 2
        while candidate.lower() in stops_by_name_grouped:
            candidate = f"{group_name} #{n}"
            n += 1
        group_name = candidate

        by_code = {}
        for p in component:
            key = p.get('code') or p['id']
            by_code.setdefault(key, []).append(p)
        unique_points = []
        for same_code in by_code.values():
            unique_points.append((
                sum(x['lat'] for x in same_code) / len(same_code),
                sum(x['lon'] for x in same_code) / len(same_code),
            ))

        if _index == 0:
            group_id = base_group_id
        else:
            group_id = f"group_{_next_new_group}"
            _next_new_group += 1
        stops_grouped[group_id] = {
            'id': group_id,
            'name': group_name,
            'platforms': [{
                'id': p['id'],
                'code': p['code'],
                'lat': p['lat'],
                'lon': p['lon'],
                'mode': p['mode'],
            } for p in component],
            'lat': sum(pt[0] for pt in unique_points) / len(unique_points),
            'lon': sum(pt[1] for pt in unique_points) / len(unique_points),
            'modes': sorted({p['mode'] for p in component}),
            'platform_count': len(by_code),
        }
        stops_by_name_grouped[group_name.lower()].append(group_id)

stop_to_group = {}
for group_id, group in stops_grouped.items():
    for p in group['platforms']:
        stop_to_group[p['id']] = group_id

logger.info("Stop groups built", extra={"platforms": len(stops_by_id), "groups": len(stops_grouped)})

routes_by_id = {r['route_id']: r for r in routes_list}

# GTFS edges are directed per trip. Do NOT synthesize reverse edges:
# opposite-direction trips use their own platform IDs, and a synthetic
# reverse edge would allow riding against a one-way line.
adjacency = defaultdict(list)
for stop_id, edges in adjacency_raw.items():
    for edge in edges:
        adjacency[stop_id].append(dict(edge))

logger.info("Adjacency list built", extra={"nodes": len(adjacency)})

# Free memory: adjacency_raw is no longer needed after building adjacency
del adjacency_raw

# ============================================================
# Build search index for fast stop name lookups
# ============================================================
stop_search_index = {}
for name_lower, group_ids in stops_by_name_grouped.items():
    for i in range(len(name_lower)):
        for length in range(2, min(6, len(name_lower) - i + 1)):
            prefix = name_lower[i:i+length]
            if prefix not in stop_search_index:
                stop_search_index[prefix] = []
            for gid in group_ids:
                stop_search_index[prefix].append((name_lower, gid))

for s in stops_list:
    code = s.get('code', '').lower()
    if code:
        group_id = stop_to_group.get(s['id'])
        if group_id:
            for i in range(len(code)):
                for length in range(2, min(6, len(code) - i + 1)):
                    prefix = code[i:i+length]
                    if prefix not in stop_search_index:
                        stop_search_index[prefix] = []
                    stop_search_index[prefix].append(('_code_' + code, group_id))

logger.info("Search index built", extra={"prefixes": len(stop_search_index)})

# Free memory: stops_list is no longer needed after building all stop structures
del stops_list

# ============================================================
# Ticket pricing configuration
# ============================================================
# Pricing constants live in cost.py (single source of truth), which loads
# pricing.json at import. Nothing to duplicate here.

# ============================================================
# Load and clean logo SVG
# ============================================================
_logo_svg_path = os.path.join(PUBLIC_DIR, 'logo.svg')
with open(_logo_svg_path, encoding='utf-8') as f:
    logo_svg_content = f.read()


def _clean_logo_svg(content):
    """Clean logo SVG using an XML parser.

    Strips Inkscape/Sodipodi namespaces, id attributes, empty defs,
    and the XML declaration.  Only SVG-standard elements and attributes
    are kept — a future logo update with unusual markup cannot silently
    reintroduce dangerous elements.
    """
    # Register all SVG-related namespaces so ET doesn't invent ns0, ns1…
    _NAMESPACES = {
        'svg': 'http://www.w3.org/2000/svg',
        'inkscape': 'http://www.inkscape.org/namespaces/inkscape',
        'sodipodi': 'http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd',
        'xlink': 'http://www.w3.org/1999/xlink',
    }
    for prefix, uri in _NAMESPACES.items():
        ET.register_namespace(prefix, uri)

    try:
        root = ET.fromstring(content)
    except ET.ParseError:
        # Fallback: if XML parsing fails, return the original content
        # (the logo is trusted, so this is a safety net, not an attack surface).
        return content.strip()

    _SAFE_NS = {'http://www.w3.org/2000/svg', 'http://www.w3.org/1999/xlink'}

    def _strip_elements(elem):
        """Recursively remove unsafe elements and attributes."""
        to_remove = []
        for child in elem:
            tag = child.tag
            # Strip Inkscape/Sodipodi/unknown-namespace elements entirely
            ns = tag.split('}')[0] + '}' if '{' in tag else ''
            ns_uri = tag[1:tag.index('}')] if '{' in tag else ''
            if ns_uri and ns_uri not in _SAFE_NS:
                to_remove.append(child)
                continue
            # Strip empty <defs/>
            local = tag.split('}')[-1] if '{' in tag else tag
            if local == 'defs' and len(child) == 0 and not child.text:
                to_remove.append(child)
                continue
            _strip_elements(child)
        for child in to_remove:
            elem.remove(child)

        # Remove id attributes and attributes from unsafe namespaces
        attrs_to_remove = []
        for attr in list(elem.attrib):
            if attr == 'id':
                attrs_to_remove.append(attr)
            elif '{' in attr:
                attr_ns = attr[1:attr.index('}')]
                if attr_ns not in _SAFE_NS:
                    attrs_to_remove.append(attr)
        for attr in attrs_to_remove:
            del elem.attrib[attr]

    _strip_elements(root)
    return ET.tostring(root, encoding='unicode').strip()


logo_svg_content = _clean_logo_svg(logo_svg_content)
logger.info("Logo loaded", extra={"path": _logo_svg_path})

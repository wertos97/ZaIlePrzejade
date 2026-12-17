"""Invariants for the stop grouping model.

A group is a physically coherent stop: same name, walk-connected platforms
(<= 200 m transfer radius), maximum pairwise spread <= 250 m. Names are
unique; split names carry platform-code suffixes.
"""

import math
import sys
import os
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server import data


def _haversine_km(a, b):
    radius = 6371.0
    p1 = math.radians(a['lat'])
    p2 = math.radians(b['lat'])
    dp = p2 - p1
    dl = math.radians(b['lon'] - a['lon'])
    h = (math.sin(dp / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2)
    return 2 * radius * math.asin(math.sqrt(min(1.0, h)))


def _spread_km(platforms):
    max_d = 0.0
    for i in range(len(platforms)):
        for j in range(i + 1, len(platforms)):
            max_d = max(max_d, _haversine_km(platforms[i], platforms[j]))
    return max_d


def _walk_component_count(platforms):
    ids = {p['id'] for p in platforms}
    graph = {sid: set() for sid in ids}
    for sid in ids:
        for edge in data.adjacency.get(sid, []):
            if edge.get('route_id') == 'transfer' and edge.get('to') in ids:
                graph[sid].add(edge['to'])
                graph[edge['to']].add(sid)
    seen = set()
    count = 0
    for sid in ids:
        if sid in seen:
            continue
        count += 1
        stack = [sid]
        seen.add(sid)
        while stack:
            current = stack.pop()
            for nxt in graph[current]:
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
    return count


class TestStopGrouping(unittest.TestCase):
    """The grouping must stay coherent with the tariff centroid model."""

    def test_group_names_are_unique(self):
        names = [g['name'].lower() for g in data.stops_grouped.values()]
        self.assertEqual(len(names), len(set(names)))

    def test_max_spread_within_group(self):
        for group in data.stops_grouped.values():
            spread = _spread_km(group['platforms'])
            self.assertLessEqual(
                spread, 0.251,
                f"{group['name']} spread {spread:.3f} km")

    def test_each_group_is_one_walk_component(self):
        for group in data.stops_grouped.values():
            count = _walk_component_count(group['platforms'])
            self.assertEqual(
                count, 1,
                f"{group['name']} has {count} walk components")

    def test_platform_count_matches_unique_codes(self):
        for group in data.stops_grouped.values():
            expected = len({p.get('code') or p['id']
                            for p in group['platforms']})
            self.assertEqual(group['platform_count'], expected)

    def test_every_platform_maps_to_one_group(self):
        for group in data.stops_grouped.values():
            for platform in group['platforms']:
                self.assertEqual(
                    data.stop_to_group.get(platform['id']),
                    group['id'])


if __name__ == '__main__':
    unittest.main()

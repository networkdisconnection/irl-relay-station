#!/usr/bin/env python3
"""產生 app/relay/mainland.json：中國大陸的大概範圍，用來判斷「這個點要不要丟掉」。

    curl -sS https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_50m_admin_0_countries.geojson \
      | python3 tools/mainland.py > app/relay/mainland.json

來源是 Natural Earth 1:50m（公有領域）。它的資料裡，台灣、香港、澳門本來就是分開的。
這裡只留 0.05 度（約 5 公里）的精細度；邊界附近怎麼算，在 app/relay/place.py。
"""
import json
import math
import sys


def simplify(points, most):
    """Douglas–Peucker：去掉偏離直線不到 most 度的點。"""
    if len(points) < 3:
        return points
    (ax, ay), (bx, by) = points[0], points[-1]
    dx, dy = bx - ax, by - ay
    size = math.hypot(dx, dy)
    far, at = 0, 0
    for i in range(1, len(points) - 1):
        x, y = points[i]
        d = abs(dx * (ay - y) - dy * (ax - x)) / size if size else math.hypot(x - ax, y - ay)
        if d > far:
            far, at = d, i
    return simplify(points[:at + 1], most)[:-1] + simplify(points[at:], most) if far > most else [points[0], points[-1]]


def ring(points):
    half = len(points) // 2
    out = simplify(points[:half + 1], .05)[:-1] + simplify(points[half:], .05)
    return [[round(x * 100), round(y * 100)] for x, y in out[:-1]]


china = next(f for f in json.load(sys.stdin)['features'] if f['properties']['ADM0_A3'] == 'CHN')['geometry']
rings = [ring([(x, y) for x, y, *_ in polygon[0]]) for polygon in china['coordinates']]
json.dump(sorted((r for r in rings if len(r) > 2), key=len, reverse=True), sys.stdout, separators=(',', ':'))
print()

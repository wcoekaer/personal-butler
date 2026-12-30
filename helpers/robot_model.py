"""Makes hud/robot-arm.json: the arm on the display (robot.py), as some two hundred triangles per link instead of ten thousand.

    python3 -m venv /tmp/mesh && /tmp/mesh/bin/pip install numpy scipy scikit-image fast-simplification
    /tmp/mesh/bin/python helpers/robot_model.py <folder with arm.json and arm.bin> hud/robot-arm.json

The input is the CRX-5iA of FANUC's fanuc_description (Apache 2.0), already converted to indexed millimeters: arm.json lists
[link, material, byte offset, vertices, indexes], arm.bin holds position and normal of each vertex as floats, then the indexes.

A link is hundreds of loose parts, inside and out. So each one is filled as a solid in a grid, gets one closed skin, and that skin is
simplified. A triangle takes the color of the original part nearest to it.
"""
import json
import sys
from pathlib import Path

import fast_simplification
import numpy as np
from scipy import ndimage, spatial
from skimage import measure

GRID = 4.0                                    # millimeters
TRIANGLES = [230, 220, 300, 230, 300, 210, 110]
DARK, ACCENT = {(0, 3), (0, 4), (6, 0), (6, 1)}, {(1, 1), (3, 1)}
SKIP = {(0, 0), (0, 1), (0, 2), (4, 0), (4, 2), (5, 1)}                             # connectors and lettering
CREDIT = "CRX-5iA geometry simplified from FANUC's fanuc_description, (c) FANUC America Corporation and FANUC CORPORATION, Apache License 2.0"


def samples(points, faces):
    """Points all over the surface, closer together than the grid."""
    a, b, c = (points[faces[:, i]] for i in range(3))
    out = [points]
    longest = np.sqrt(np.maximum.reduce([((b - a) ** 2).sum(1), ((c - b) ** 2).sum(1), ((a - c) ** 2).sum(1)]))
    steps = np.maximum(1, np.ceil(longest / (GRID / 2))).astype(int)
    for n in np.unique(steps):
        u, v = np.meshgrid(np.arange(n + 1) / n, np.arange(n + 1) / n)
        u, v = u[u + v <= 1], v[u + v <= 1]
        i = steps == n
        out.append((a[i, None] + u[None, :, None] * (b - a)[i, None] + v[None, :, None] * (c - a)[i, None]).reshape(-1, 3))
    return np.concatenate(out)


def skin(cloud, want):
    pad = 8
    low = cloud.min(axis=0) - pad * GRID
    cell = np.round((cloud - low) / GRID).astype(int)
    solid = np.zeros(cell.max(axis=0) + pad + 1, bool)
    solid[tuple(cell.T)] = True
    solid = ndimage.binary_closing(solid, iterations=3)
    for axis in range(3):                                                           # a tube is open at its ends: fill it slice by slice
        solid = np.stack([ndimage.binary_fill_holes(s) for s in np.moveaxis(solid, axis, 0)], axis=0)
        solid = np.moveaxis(solid, 0, axis)
    points, faces, _, _ = measure.marching_cubes(ndimage.gaussian_filter(solid.astype("f4"), 0.8), 0.5)
    points = (points * GRID + low).astype("f4")
    for _ in range(6):                                                              # one pass can stop early
        if len(faces) > want:
            points, faces = fast_simplification.simplify(points, faces.astype("i4"), target_count=want, agg=7)
    return np.round(points).astype(int), faces


def main(source, target):
    raw, links, parts = (source / "arm.bin").read_bytes(), {}, []
    for link, material, offset, n, k in json.loads((source / "arm.json").read_text()):
        if (link, material) not in SKIP:
            points = np.frombuffer(raw, "<f4", n * 6, offset).reshape(-1, 6)[:, :3]
            faces = np.frombuffer(raw, "<u2", k, offset + n * 24).reshape(-1, 3).astype(int)
            color = "dark" if (link, material) in DARK else "accent" if (link, material) in ACCENT else "light"
            links.setdefault(link, []).append((color, samples(points, faces)))
    for link, colored in sorted(links.items()):
        cloud = np.concatenate([c for _, c in colored])
        names = np.concatenate([np.full(len(c), color) for color, c in colored])
        points, faces = skin(cloud, TRIANGLES[link])
        a, b, c = (points[faces[:, i]] for i in range(3))
        normal = np.cross(b - a, c - a)
        faces, middle = faces[np.abs(normal).sum(axis=1) > 0], ((a + b + c) / 3)[np.abs(normal).sum(axis=1) > 0]
        inside = ((a * np.cross(b, c)).sum(axis=1)).sum() < 0                         # corners run counterclockwise, seen from outside
        near = names[spatial.cKDTree(cloud).query(middle)[1]]
        for color in np.unique(near):
            used, mine = np.unique(faces[near == color], return_inverse=True)
            mine = mine.reshape(-1, 3)[:, ::-1] if inside else mine.reshape(-1, 3)
            parts.append({"link": link, "color": str(color), "points": points[used].reshape(-1).tolist(), "faces": mine.reshape(-1).tolist()})
            print("link %d %-6s %4d triangles" % (link, color, len(mine)))
    target.write_text(json.dumps({"credit": CREDIT, "parts": parts}, separators=(",", ":")) + "\n")
    print(target, target.stat().st_size, "bytes")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))

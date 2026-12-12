"""Render the transparent 2× Capillary sprite sheet. NumPy and PyQt6 are build-time only."""
from math import cos, pi, sin, tau
from pathlib import Path

import numpy as np
from PyQt6.QtGui import QImage


TILE = 128  # Physical pixels for the 64 logical pixel overlay.
FRAMES = 160  # One 2.8 s sheet at 17.5 ms per pose, close to the 18 ms paint tick.


def render():
    axis = (np.arange(TILE, dtype=np.float32) + .5 - TILE / 2) / 2
    x, y = axis[None, :], axis[:, None]
    # Sweep a tapered stroke from its fine outer tail to its rounded inner head.
    # Sample the distance field offline; the browser only blits finished frames.
    stroke = np.linspace(0, 1, 21)
    body = np.array([69, 104, 213], dtype=np.float32)
    light = np.array([177, 222, 255], dtype=np.float32)
    reflection = np.array([68, 213, 225], dtype=np.float32)
    halo = np.array([67, 101, 149], dtype=np.float32)
    # A fixed sky tint keeps the five drops in the same pool of light.
    sky = .5 - (x + y) / 88
    rows = (FRAMES + 7) // 8
    atlas = np.zeros((rows * TILE, 8 * TILE, 4), dtype=np.uint8)
    for frame in range(FRAMES):
        # Start both rhythms on the inward sweep; whole cycles meet at the seam.
        cycle = frame / FRAMES
        breath = tau * (.7 + 3 * cycle)
        spin = tau * (.7 + 5 * cycle)
        t = .5 - .5 * cos(breath)
        extent = t * t * (3 - 2 * t)
        curl = 1 - extent
        turn = (2 / 5) * (spin + .82 * sin(spin))
        arc = .84 * curl + .09 * extent
        radius = 10.8 + 13.6 * extent + (3.9 * curl + 1.5 * extent) * (1 - stroke) ** 1.3
        thickness = (.75 * curl + 3.4 * extent
                     + (2.85 * curl + 1.85 * extent) * np.sin(stroke * pi / 2))
        distance = np.full((TILE, TILE), np.inf, dtype=np.float32)
        for blade in range(5):
            angle = turn + blade * tau / 5 - pi / 2 + (stroke - .5) * arc
            for cx, cy, r in zip(radius * np.cos(angle), radius * np.sin(angle), thickness):
                edge = np.hypot(x - float(cx), y - float(cy)) - float(r)
                np.minimum(distance, edge, out=distance)

        # Fixed light: only the liquid silhouette moves, not the highlight.
        dy, dx = np.gradient(distance, .5)
        bevel = np.clip(1 + distance / (3 + extent), 0, 1)
        scale = bevel / np.maximum(np.hypot(dx, dy), 1e-4)
        nx, ny, nz = dx * scale, dy * scale, np.sqrt(np.maximum(0, 1 - bevel ** 2))
        diffuse = np.clip(.48 + .52 * (-.42 * nx - .72 * ny + .54 * nz), 0, 1)
        # Broad blue body, a narrow catchlight, and a turquoise reflection on
        # the lower bevel. The reflection follows the surface, not a timer.
        sheen = np.clip(-.32 * nx - .58 * ny + .75 * nz, 0, 1) ** 22
        bounce = np.clip(.46 * nx + .84 * ny + .28 * nz, 0, 1) ** 5
        tint = np.clip(.22 * sky + .77 * diffuse, 0, 1)
        ink = body + (light - body) * tint[..., None]
        ink += (reflection - ink) * (.73 * bounce)[..., None]
        ink += (255 - ink) * (.84 * sheen + .26 * bevel ** 5)[..., None]

        coverage = np.clip(.5 - 2 * distance, 0, 1)
        outside = np.maximum(distance, 0)
        # A single blue-grey fringe lifts the drops off both paper and ink.
        shadow = (.32 + .05 * curl) * np.exp(-(outside / 2.3) ** 2)
        alpha = coverage + shadow * (1 - coverage)
        row, col = divmod(frame, 8)
        tile = atlas[row*TILE:(row+1)*TILE, col*TILE:(col+1)*TILE]
        # Keep the fringe RGB uniform, including in transparent pixels.
        blend = coverage / np.maximum(alpha, 1e-8)
        tile[..., :3] = np.rint(halo + (ink - halo) * blend[..., None])
        tile[..., 3] = np.rint(alpha * 255)
    image = QImage(atlas.data, atlas.shape[1], atlas.shape[0], atlas.strides[0], QImage.Format.Format_RGBA8888)
    target = Path(__file__).resolve().parent / 'config' / 'ui' / 'capillary.png'
    if not image.save(str(target)):
        raise OSError(f'Could not write {target}')


if __name__ == '__main__':
    render()

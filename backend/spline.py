"""Closed centripetal Catmull-Rom spline track with arc-length parameterization.

Converts user-drawn GCJ-02 control points to WGS-84, projects them onto a local tangent plane
in meters, fits a closed centripetal Catmull-Rom spline (alpha=0.5, cusp- and loop-free even
for uneven straightaway vs. bend point spacing), and precomputes arc-length, unit tangents,
unit normals, and smoothed curvature for realistic motion simulation.
"""

from __future__ import annotations

import bisect
import math
from dataclasses import dataclass
from typing import Sequence

from backend.coords import LocalProjection, gcj02_to_wgs84, wgs84_to_gcj02


@dataclass(frozen=True)
class TrackSample:
    """Evaluated kinematic frame at arc-length ``s`` along the closed track."""

    s: float
    x: float
    y: float
    tx: float  # Unit tangent X (east)
    ty: float  # Unit tangent Y (north)
    nx: float  # Unit left normal X (perpendicular to running direction)
    ny: float  # Unit left normal Y
    curvature: float  # Smoothed signed curvature (rad / m)


def _dist(p0: tuple[float, float], p1: tuple[float, float]) -> float:
    return math.hypot(p1[0] - p0[0], p1[1] - p0[1])


def _centripetal_catmull_rom_point(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    u: float,
    alpha: float = 0.5,
) -> tuple[float, float]:
    """Evaluate one point at normalized parameter u in [0, 1] between p1 and p2."""
    d01 = max(_dist(p0, p1), 1e-4)
    d12 = max(_dist(p1, p2), 1e-4)
    d23 = max(_dist(p2, p3), 1e-4)

    t0 = 0.0
    t1 = t0 + d01 ** alpha
    t2 = t1 + d12 ** alpha
    t3 = t2 + d23 ** alpha

    t = t1 + u * (t2 - t1)

    def lerp(
        pa: tuple[float, float],
        pb: tuple[float, float],
        ta: float,
        tb: float,
    ) -> tuple[float, float]:
        denom = tb - ta
        if abs(denom) < 1e-9:
            return pa
        w1 = (tb - t) / denom
        w2 = (t - ta) / denom
        return (w1 * pa[0] + w2 * pb[0], w1 * pa[1] + w2 * pb[1])

    a1 = lerp(p0, p1, t0, t1)
    a2 = lerp(p1, p2, t1, t2)
    a3 = lerp(p2, p3, t2, t3)
    b1 = lerp(a1, a2, t0, t2)
    b2 = lerp(a2, a3, t1, t3)
    return lerp(b1, b2, t1, t2)


class ClosedTrackSpline:
    """Closed smooth athletic track loop parameterized by exact arc length in meters."""

    def __init__(
        self,
        gcj_points: Sequence[tuple[float, float]],
        *,
        reverse: bool = False,
        sample_step_m: float = 0.35,
    ) -> None:
        if len(gcj_points) < 3:
            raise ValueError("至少需要 3 个控制点才能构成闭合跑道环线")

        pts_gcj = [(float(lat), float(lon)) for lat, lon in gcj_points]
        if reverse:
            pts_gcj = [pts_gcj[0], *reversed(pts_gcj[1:])]

        # Convert GCJ-02 control points -> exact WGS-84
        wgs_raw = [gcj02_to_wgs84(lat, lon) for lat, lon in pts_gcj]
        ref_lat = sum(p[0] for p in wgs_raw) / len(wgs_raw)
        ref_lon = sum(p[1] for p in wgs_raw) / len(wgs_raw)
        self.projection = LocalProjection.from_wgs84(ref_lat, ref_lon)

        # Project to local ENU meters and deduplicate consecutive near-identical points
        local_ctrl: list[tuple[float, float]] = []
        for lat, lon in wgs_raw:
            xy = self.projection.to_local(lat, lon)
            if not local_ctrl or _dist(local_ctrl[-1], xy) >= 0.3:
                local_ctrl.append(xy)
        if len(local_ctrl) > 1 and _dist(local_ctrl[0], local_ctrl[-1]) < 0.3:
            local_ctrl.pop()

        if len(local_ctrl) < 3:
            raise ValueError("有效不重合控制点不足 3 个，请分散点击跑道关键点")

        self.control_points_local = local_ctrl
        self.control_points_gcj = pts_gcj

        # Compute raw polygon perimeter and signed area (shoelace formula: >0 => CCW)
        self.polygon_length_m = 0.0
        signed_area_2 = 0.0
        n = len(local_ctrl)
        for i in range(n):
            p_curr = local_ctrl[i]
            p_next = local_ctrl[(i + 1) % n]
            self.polygon_length_m += _dist(p_curr, p_next)
            signed_area_2 += p_curr[0] * p_next[1] - p_next[0] * p_curr[1]
        self.direction = "ccw" if signed_area_2 >= 0 else "cw"

        # Sample closed centripetal Catmull-Rom spline densely
        dense_xy: list[tuple[float, float]] = []
        for i in range(n):
            p0 = local_ctrl[(i - 1) % n]
            p1 = local_ctrl[i]
            p2 = local_ctrl[(i + 1) % n]
            p3 = local_ctrl[(i + 2) % n]
            seg_len = _dist(p1, p2)
            steps = max(12, int(math.ceil(seg_len / max(sample_step_m, 0.1))))
            for k in range(steps):
                u = k / steps
                dense_xy.append(_centripetal_catmull_rom_point(p0, p1, p2, p3, u))

        # Build cumulative arc-length table (with closing point at index m)
        m = len(dense_xy)
        s_vals: list[float] = [0.0]
        for i in range(m):
            p_curr = dense_xy[i]
            p_next = dense_xy[(i + 1) % m]
            s_vals.append(s_vals[-1] + _dist(p_curr, p_next))

        self.lap_length_m = s_vals[-1]
        if self.lap_length_m < 10.0:
            raise ValueError("绘制的跑道总周长过短（不足 10 米），请在地图上放大后重新描点")

        self._s = s_vals  # length m + 1, _s[0] = 0, _s[m] = lap_length_m
        self._x = [p[0] for p in dense_xy] + [dense_xy[0][0]]
        self._y = [p[1] for p in dense_xy] + [dense_xy[0][1]]

        # Compute periodic unit tangents, left normals, and raw curvature
        tx = [0.0] * m
        ty = [0.0] * m
        angles = [0.0] * m
        for i in range(m):
            i_prev = (i - 1) % m
            i_next = (i + 1) % m
            dx = dense_xy[i_next][0] - dense_xy[i_prev][0]
            dy = dense_xy[i_next][1] - dense_xy[i_prev][1]
            norm = math.hypot(dx, dy)
            if norm < 1e-9:
                tx[i], ty[i] = 1.0, 0.0
            else:
                tx[i], ty[i] = dx / norm, dy / norm
            angles[i] = math.atan2(ty[i], tx[i])

        raw_kappa = [0.0] * m
        for i in range(m):
            i_prev = (i - 1) % m
            i_next = (i + 1) % m
            dtheta = angles[i_next] - angles[i_prev]
            # Wrap to (-pi, pi]
            while dtheta > math.pi:
                dtheta -= 2.0 * math.pi
            while dtheta <= -math.pi:
                dtheta += 2.0 * math.pi
            ds_prev = self._s[i] - self._s[i - 1] if i > 0 else self._s[m] - self._s[m - 1]
            ds_next = self._s[i + 1] - self._s[i]
            ds = max(ds_prev + ds_next, 1e-6)
            raw_kappa[i] = dtheta / ds

        # Smooth curvature over a ~5m window so bend deceleration anticipates corners cleanly
        avg_ds = self.lap_length_m / m
        half_win = max(1, int(round(3.5 / max(avg_ds, 0.05))))
        smooth_kappa = [0.0] * m
        win_size = 2 * half_win + 1
        for i in range(m):
            acc = 0.0
            for offset in range(-half_win, half_win + 1):
                acc += raw_kappa[(i + offset) % m]
            smooth_kappa[i] = acc / win_size

        self._tx = tx + [tx[0]]
        self._ty = ty + [ty[0]]
        self._kappa = smooth_kappa + [smooth_kappa[0]]

    def sample(self, s: float) -> TrackSample:
        """Evaluate position, tangent, normal, and curvature at arc-length ``s`` (meters)."""
        s_mod = s % self.lap_length_m
        idx = bisect.bisect_right(self._s, s_mod) - 1
        idx = max(0, min(idx, len(self._s) - 2))

        s0 = self._s[idx]
        s1 = self._s[idx + 1]
        frac = (s_mod - s0) / (s1 - s0) if (s1 - s0) > 1e-9 else 0.0

        x = self._x[idx] + frac * (self._x[idx + 1] - self._x[idx])
        y = self._y[idx] + frac * (self._y[idx + 1] - self._y[idx])

        tx_raw = self._tx[idx] + frac * (self._tx[idx + 1] - self._tx[idx])
        ty_raw = self._ty[idx] + frac * (self._ty[idx + 1] - self._ty[idx])
        t_norm = math.hypot(tx_raw, ty_raw)
        if t_norm < 1e-9:
            tx, ty = 1.0, 0.0
        else:
            tx, ty = tx_raw / t_norm, ty_raw / t_norm

        # Leftward unit normal perpendicular to running tangent
        nx, ny = -ty, tx
        kappa = self._kappa[idx] + frac * (self._kappa[idx + 1] - self._kappa[idx])

        return TrackSample(
            s=s_mod,
            x=x,
            y=y,
            tx=tx,
            ty=ty,
            nx=nx,
            ny=ny,
            curvature=kappa,
        )

    def local_to_wgs84_and_gcj02(
        self, east_m: float, north_m: float
    ) -> tuple[tuple[float, float], tuple[float, float]]:
        """Convert local ENU meters to both WGS-84 and GCJ-02 coordinates."""
        wgs_lat, wgs_lon = self.projection.to_wgs84(east_m, north_m)
        gcj_lat, gcj_lon = wgs84_to_gcj02(wgs_lat, wgs_lon)
        return (wgs_lat, wgs_lon), (gcj_lat, gcj_lon)

    def preview_gcj02(self, num_points: int = 180) -> list[list[float]]:
        """Return closed list of [lat, lon] GCJ-02 points for rendering the smooth track on Leaflet."""
        n = max(36, num_points)
        pts: list[list[float]] = []
        for i in range(n + 1):
            s = (i / n) * self.lap_length_m
            sample = self.sample(s)
            _, (gcj_lat, gcj_lon) = self.local_to_wgs84_and_gcj02(sample.x, sample.y)
            pts.append([round(gcj_lat, 7), round(gcj_lon, 7)])
        return pts

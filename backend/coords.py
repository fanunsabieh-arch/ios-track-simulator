"""Geodetic utilities and high-precision GCJ-02 <-> WGS-84 coordinate conversion.

Frontend maps (Gaode / AutoNavi) use the GCJ-02 ("Mars") coordinate system, whereas iOS
CoreLocation / Developer LocationSimulation expects raw WGS-84 GPS coordinates.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

# Krasovsky 1940 ellipsoid constants used by China's GCJ-02 projection
_A = 6378245.0
_EE = 0.00669342162296594323

# WGS-84 ellipsoid constants for local tangent-plane (ENU) projection
_WGS84_A = 6378137.0
_WGS84_F = 1.0 / 298.257223563
_WGS84_E2 = _WGS84_F * (2.0 - _WGS84_F)
_EARTH_MEAN_RADIUS_M = 6371008.8


def out_of_china(lat: float, lon: float) -> bool:
    """Return True if coordinates fall outside the GCJ-02 China bounding box."""
    return lon < 72.004 or lon > 137.8347 or lat < 0.8293 or lat > 55.8271


def _transform_lat(x: float, y: float) -> float:
    ret = (
        -100.0
        + 2.0 * x
        + 3.0 * y
        + 0.2 * y * y
        + 0.1 * x * y
        + 0.2 * math.sqrt(abs(x))
    )
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(y * math.pi) + 40.0 * math.sin(y / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (160.0 * math.sin(y / 12.0 * math.pi) + 320.0 * math.sin(y * math.pi / 30.0)) * 2.0 / 3.0
    return ret


def _transform_lon(x: float, y: float) -> float:
    ret = (
        300.0
        + x
        + 2.0 * y
        + 0.1 * x * x
        + 0.1 * x * y
        + 0.1 * math.sqrt(abs(x))
    )
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(x * math.pi) + 40.0 * math.sin(x / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (150.0 * math.sin(x / 12.0 * math.pi) + 300.0 * math.sin(x / 30.0 * math.pi)) * 2.0 / 3.0
    return ret


def _gcj_delta(lat: float, lon: float) -> tuple[float, float]:
    dlat = _transform_lat(lon - 105.0, lat - 35.0)
    dlon = _transform_lon(lon - 105.0, lat - 35.0)
    rad_lat = math.radians(lat)
    magic = math.sin(rad_lat)
    magic = 1.0 - _EE * magic * magic
    sqrt_magic = math.sqrt(magic)
    dlat = (dlat * 180.0) / ((_A * (1.0 - _EE)) / (magic * sqrt_magic) * math.pi)
    dlon = (dlon * 180.0) / (_A / sqrt_magic * math.cos(rad_lat) * math.pi)
    return dlat, dlon


def wgs84_to_gcj02(wgs_lat: float, wgs_lon: float) -> tuple[float, float]:
    """Convert WGS-84 (GPS) coordinates to GCJ-02 (Gaode/AMap)."""
    if out_of_china(wgs_lat, wgs_lon):
        return wgs_lat, wgs_lon
    dlat, dlon = _gcj_delta(wgs_lat, wgs_lon)
    return wgs_lat + dlat, wgs_lon + dlon


def gcj02_to_wgs84(
    gcj_lat: float,
    gcj_lon: float,
    *,
    tolerance: float = 1e-10,
    max_iter: int = 20,
) -> tuple[float, float]:
    """Convert GCJ-02 (Gaode/AMap) coordinates to exact WGS-84 (GPS) via fixed-point iteration.

    Unlike single-step subtraction (which leaves ~0.5–2 m residual error), fixed-point
    iteration converges in 4–6 steps to < 1e-10 deg (< 0.02 mm).
    """
    if out_of_china(gcj_lat, gcj_lon):
        return gcj_lat, gcj_lon

    # Initial guess via single-step inverse
    dlat, dlon = _gcj_delta(gcj_lat, gcj_lon)
    wgs_lat = gcj_lat - dlat
    wgs_lon = gcj_lon - dlon

    for _ in range(max_iter):
        pred_lat, pred_lon = wgs84_to_gcj02(wgs_lat, wgs_lon)
        err_lat = pred_lat - gcj_lat
        err_lon = pred_lon - gcj_lon
        wgs_lat -= err_lat
        wgs_lon -= err_lon
        if abs(err_lat) < tolerance and abs(err_lon) < tolerance:
            break

    return wgs_lat, wgs_lon


def haversine_distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute great-circle distance in meters between two WGS-84 coordinates."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi * 0.5) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda * 0.5) ** 2
    )
    return 2.0 * _EARTH_MEAN_RADIUS_M * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


@dataclass(frozen=True)
class LocalProjection:
    """Local East-North tangent-plane projection (in meters) anchored at a WGS-84 reference point."""

    ref_lat: float
    ref_lon: float
    meters_per_deg_lat: float
    meters_per_deg_lon: float

    @classmethod
    def from_wgs84(cls, ref_lat: float, ref_lon: float) -> "LocalProjection":
        phi = math.radians(ref_lat)
        sin_phi = math.sin(phi)
        denom = 1.0 - _WGS84_E2 * sin_phi * sin_phi
        sqrt_denom = math.sqrt(denom)
        # Meridional radius of curvature (M) and prime vertical radius of curvature (N)
        m_radius = _WGS84_A * (1.0 - _WGS84_E2) / (denom * sqrt_denom)
        n_radius = _WGS84_A / sqrt_denom
        meters_per_deg_lat = m_radius * math.pi / 180.0
        meters_per_deg_lon = n_radius * math.cos(phi) * math.pi / 180.0
        return cls(
            ref_lat=ref_lat,
            ref_lon=ref_lon,
            meters_per_deg_lat=meters_per_deg_lat,
            meters_per_deg_lon=meters_per_deg_lon,
        )

    def to_local(self, wgs_lat: float, wgs_lon: float) -> tuple[float, float]:
        """Convert WGS-84 (lat, lon) to local (east_m, north_m)."""
        east = (wgs_lon - self.ref_lon) * self.meters_per_deg_lon
        north = (wgs_lat - self.ref_lat) * self.meters_per_deg_lat
        return east, north

    def to_wgs84(self, east_m: float, north_m: float) -> tuple[float, float]:
        """Convert local (east_m, north_m) back to WGS-84 (lat, lon)."""
        wgs_lat = self.ref_lat + north_m / self.meters_per_deg_lat
        wgs_lon = self.ref_lon + east_m / self.meters_per_deg_lon
        return wgs_lat, wgs_lon

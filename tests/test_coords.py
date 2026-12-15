"""Unit tests for GCJ-02 <-> WGS-84 coordinate conversion and local ENU projection."""

import pytest

from backend.coords import (
    LocalProjection,
    gcj02_to_wgs84,
    haversine_distance,
    out_of_china,
    wgs84_to_gcj02,
)


@pytest.mark.parametrize(
    "name,gcj_lat,gcj_lon",
    [
        ("Tsinghua Beijing", 40.00292, 116.33245),
        ("Fudan Shanghai", 31.29435, 121.50398),
        ("Tianhe Guangzhou", 23.13533, 113.32485),
        ("Chengdu", 30.65860, 104.06485),
        ("Shenzhen", 22.54310, 114.05787),
    ],
)
def test_gcj02_wgs84_roundtrip_submillimeter(name: str, gcj_lat: float, gcj_lon: float) -> None:
    wgs_lat, wgs_lon = gcj02_to_wgs84(gcj_lat, gcj_lon)
    # In China, WGS-84 and GCJ-02 should differ by ~100m - 700m
    shift_m = haversine_distance(gcj_lat, gcj_lon, wgs_lat, wgs_lon)
    assert 50.0 < shift_m < 800.0, f"{name}: unexpected GCJ-WGS shift {shift_m:.2f} m"

    # Forward transform must recover the exact GCJ-02 coordinate within < 1 mm
    rt_lat, rt_lon = wgs84_to_gcj02(wgs_lat, wgs_lon)
    rt_err_m = haversine_distance(gcj_lat, gcj_lon, rt_lat, rt_lon)
    assert rt_err_m < 0.001, f"{name}: roundtrip error {rt_err_m:.6f} m exceeds 1 mm"


def test_known_beijing_offset_direction() -> None:
    # Beijing Tiananmen WGS-84 -> GCJ-02 shifts slightly north and ~500m east
    wgs_lat, wgs_lon = 39.908722, 116.397499
    gcj_lat, gcj_lon = wgs84_to_gcj02(wgs_lat, wgs_lon)
    assert gcj_lat > wgs_lat
    assert gcj_lon > wgs_lon
    back_lat, back_lon = gcj02_to_wgs84(gcj_lat, gcj_lon)
    assert haversine_distance(wgs_lat, wgs_lon, back_lat, back_lon) < 0.001


@pytest.mark.parametrize(
    "lat,lon",
    [
        (35.681236, 139.767125),  # Tokyo
        (40.712776, -74.005974),  # New York
        (51.507351, -0.127758),   # London
    ],
)
def test_outside_china_unchanged(lat: float, lon: float) -> None:
    assert out_of_china(lat, lon)
    assert wgs84_to_gcj02(lat, lon) == (lat, lon)
    assert gcj02_to_wgs84(lat, lon) == (lat, lon)


def test_local_projection_accuracy() -> None:
    proj = LocalProjection.from_wgs84(40.0029, 116.3324)
    wgs_lat, wgs_lon = proj.to_wgs84(100.0, 200.0)
    east, north = proj.to_local(wgs_lat, wgs_lon)
    assert abs(east - 100.0) < 1e-6
    assert abs(north - 200.0) < 1e-6

    # Check Euclidean distance agrees closely with Haversine distance
    h_dist = haversine_distance(40.0029, 116.3324, wgs_lat, wgs_lon)
    e_dist = (100.0**2 + 200.0**2) ** 0.5
    assert abs(h_dist - e_dist) < 0.5

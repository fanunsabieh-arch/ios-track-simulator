"""Unit tests for ClosedTrackSpline geometry and RealisticMotionEngine physics."""

import math

from backend.engine import RealisticMotionEngine
from backend.models import SimulationConfig
from backend.presets import _generate_standard_400m_track_gcj02
from backend.spline import ClosedTrackSpline


def test_standard_400m_track_spline_length_and_direction() -> None:
    pts = _generate_standard_400m_track_gcj02(40.00292, 116.33245)
    spline = ClosedTrackSpline([(p[0], p[1]) for p in pts])
    assert 395.0 < spline.lap_length_m < 406.0, f"Expected ~400m track, got {spline.lap_length_m:.2f}m"
    assert spline.direction == "ccw"

    rev_spline = ClosedTrackSpline([(p[0], p[1]) for p in pts], reverse=True)
    assert rev_spline.direction == "cw"
    assert abs(rev_spline.lap_length_m - spline.lap_length_m) < 0.5


def test_spline_curvature_higher_in_bends_than_straights() -> None:
    pts = _generate_standard_400m_track_gcj02(40.00292, 116.33245)
    spline = ClosedTrackSpline([(p[0], p[1]) for p in pts])

    kappas = [abs(spline.sample(s).curvature) for s in range(0, int(spline.lap_length_m), 2)]
    assert min(kappas) < 0.005  # straightaways nearly zero curvature
    assert max(kappas) > 0.020  # 36.8m bends -> kappa ~ 0.027


def test_startup_acceleration_and_bend_slowdown() -> None:
    pts = _generate_standard_400m_track_gcj02(40.00292, 116.33245)
    cfg = SimulationConfig(
        points=pts,
        target_mode="laps",
        target_laps=1.5,
        base_pace_sec_per_km=300.0,  # 3.333 m/s
        pace_variation_pct=0.0,      # isolate startup + bend slowdown deterministically
        drift_radius_m=0.0,
        dry_run=True,
        seed=42,
    )
    engine = RealisticMotionEngine(cfg)
    init = engine.initial_frame()
    assert init.telemetry.speed_mps < 1.6  # starts around 42% (~1.4 m/s)

    speeds_startup = []
    bend_speeds = []
    straight_speeds = []
    for _ in range(200):
        res = engine.step(1.0)
        t = res.telemetry.elapsed_sec
        if t <= 11.0:
            speeds_startup.append(res.telemetry.speed_mps)
        elif not res.completed:
            if res.telemetry.in_bend:
                bend_speeds.append(res.telemetry.speed_mps)
            else:
                straight_speeds.append(res.telemetry.speed_mps)
        if res.completed:
            break

    # Startup should smoothly climb from slow to cruising speed
    assert speeds_startup[0] < speeds_startup[4] < speeds_startup[9]
    assert speeds_startup[-1] > 3.0

    # Bends should average slower than straights
    assert bend_speeds and straight_speeds
    assert sum(bend_speeds) / len(bend_speeds) < sum(straight_speeds) / len(straight_speeds)


def test_smooth_pace_and_non_overlapping_normal_drift() -> None:
    pts = _generate_standard_400m_track_gcj02(40.00292, 116.33245)
    cfg = SimulationConfig(
        points=pts,
        target_mode="laps",
        target_laps=2.5,
        base_pace_sec_per_km=330.0,
        pace_variation_pct=6.0,
        drift_radius_m=1.6,
        tick_hz=1.0,
        jitter_sec=0.08,
        dry_run=True,
        seed=2026,
    )
    engine = RealisticMotionEngine(cfg)
    engine.initial_frame()

    lap1_drifts = []
    lap2_drifts = []
    prev_drift = engine._normal_drift_m
    prev_speed = None
    max_drift_jump = 0.0
    max_speed_jump = 0.0

    for _ in range(400):
        dt = engine.next_sleep_interval()
        assert 0.92 <= dt <= 1.08
        res = engine.step(dt)
        d = res.telemetry.normal_drift_m
        assert abs(d) <= cfg.drift_radius_m * 1.2
        max_drift_jump = max(max_drift_jump, abs(d - prev_drift))
        prev_drift = d

        if res.telemetry.elapsed_sec > 12.0:
            if prev_speed is not None:
                max_speed_jump = max(max_speed_jump, abs(res.telemetry.speed_mps - prev_speed))
            prev_speed = res.telemetry.speed_mps

        if res.telemetry.completed_laps == 0:
            lap1_drifts.append(d)
        elif res.telemetry.completed_laps == 1:
            lap2_drifts.append(d)

        if res.completed:
            break

    # Drift and speed should be smooth, never jumping wildly in one tick
    assert max_drift_jump < 0.45, f"Drift jump too large: {max_drift_jump:.3f}m"
    assert max_speed_jump < 0.25, f"Speed jump too large: {max_speed_jump:.3f}m/s"

    # Lap 1 and Lap 2 should not overlap pixel-for-pixel
    mean_lap1 = sum(lap1_drifts) / len(lap1_drifts)
    mean_lap2 = sum(lap2_drifts) / len(lap2_drifts)
    rms_diff = math.sqrt(
        sum((a - b) ** 2 for a, b in zip(lap1_drifts, lap2_drifts)) / min(len(lap1_drifts), len(lap2_drifts))
    )
    assert rms_diff > 0.25 or abs(mean_lap1 - mean_lap2) > 0.25


def test_real_ios_mode_locks_speed_multiplier() -> None:
    pts = _generate_standard_400m_track_gcj02(40.00292, 116.33245)
    cfg = SimulationConfig(points=pts, dry_run=False, speed_multiplier=10.0)
    engine = RealisticMotionEngine(cfg)
    assert engine.speed_multiplier == 1.0

"""Realistic running motion engine with smooth pace variation, bend slow-down, and normal GPS drift."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

from backend.models import SimulationConfig, TelemetryFrame
from backend.spline import ClosedTrackSpline


@dataclass
class EngineStepResult:
    telemetry: TelemetryFrame
    wgs84: tuple[float, float]
    gcj02: tuple[float, float]
    completed: bool


class RealisticMotionEngine:
    """Stateful runner simulation along a closed Catmull-Rom track.

    Key realism features:
    1. 10-second smooth S-curve startup acceleration (plus brief 3s ramp after resume).
    2. Low-frequency sinusoidal cadence + Ornstein-Uhlenbeck smooth random walk for pace.
    3. Curvature-driven gentle corner deceleration (~2%–5% on standard 36.5m track bends).
    4. Smooth lateral GPS drift along the track normal combining per-lap lane variation and
       a critically-damped random walk so consecutive laps never overlap pixel-for-pixel.
    5. Randomized tick interval around 1/tick_hz with +/- jitter_sec micro-jitter.
    """

    STARTUP_RAMP_SEC = 10.0
    RESUME_RAMP_SEC = 3.0

    def __init__(self, config: SimulationConfig) -> None:
        self.config = config
        self.rng = random.Random(config.seed)
        self.spline = ClosedTrackSpline(
            [(p[0], p[1]) for p in config.points],
            reverse=config.reverse,
        )

        # Real-device mode always locks speed_multiplier to 1.0x
        self.speed_multiplier = config.speed_multiplier if config.dry_run else 1.0

        self.lap_length_m = self.spline.lap_length_m
        if config.target_mode == "laps":
            self.target_laps = config.target_laps
            self.target_distance_m = config.target_laps * self.lap_length_m
        else:
            self.target_distance_m = config.target_distance_km * 1000.0
            self.target_laps = self.target_distance_m / self.lap_length_m

        self.base_speed_mps = 1000.0 / config.base_pace_sec_per_km

        # Smooth pace modulation state (slow sinusoids + Ornstein-Uhlenbeck random walk)
        self._sine_period_1 = self.rng.uniform(85.0, 135.0)
        self._sine_period_2 = self.rng.uniform(180.0, 260.0)
        self._sine_phase_1 = self.rng.uniform(0.0, 2.0 * math.pi)
        self._sine_phase_2 = self.rng.uniform(0.0, 2.0 * math.pi)
        self._pace_ou = self.rng.gauss(0.0, 0.25)
        self._pace_ou_smooth = self._pace_ou

        # Smooth normal GPS drift state (per-lap lane bias + 2nd-order filtered OU drift)
        self._last_lap_idx = 0
        self._lane_bias = self._sample_lap_lane_bias(prev=None)
        self._lane_target = self._lane_bias
        self._gps_ou = self.rng.gauss(0.0, 0.25)
        self._gps_filtered = self._gps_ou
        self._normal_drift_m = self._compute_bounded_drift()

        # Kinematic progress state
        self.tick_count = 0
        self.elapsed_sec = 0.0
        self._since_resume_sec = self.RESUME_RAMP_SEC  # no resume ramp at t=0 (startup ramp handles it)
        self.arc_s = 0.0
        self.distance_m = 0.0

        # Initial position on track
        init_sample = self.spline.sample(0.0)
        self._prev_x = init_sample.x + self._normal_drift_m * init_sample.nx
        self._prev_y = init_sample.y + self._normal_drift_m * init_sample.ny

    def _sample_lap_lane_bias(self, prev: float | None) -> float:
        """Pick a smooth lane offset for the new lap, ensuring it visibly differs from the last lap."""
        r = self.config.drift_radius_m
        if r <= 0.05:
            return 0.0
        for _ in range(8):
            candidate = self.rng.uniform(-0.65 * r, 0.65 * r)
            if prev is None or abs(candidate - prev) >= min(0.45, 0.35 * r):
                return candidate
        return -prev if prev is not None else 0.0

    def _compute_bounded_drift(self) -> float:
        r = self.config.drift_radius_m
        if r <= 1e-6:
            return 0.0
        # Combine slow per-lap lane bias and smooth continuous GPS wander
        raw = self._lane_bias + 0.55 * r * self._gps_filtered
        # Smooth soft saturation keeping excursions realistic within [-1.15*R, +1.15*R]
        max_bound = r * 1.15
        return max_bound * math.tanh(raw / max_bound)

    def notify_resumed(self) -> None:
        """Trigger a gentle 3-second re-acceleration when resuming from pause."""
        self._since_resume_sec = 0.0

    def next_sleep_interval(self) -> float:
        """Return randomized wall-clock interval around 1/tick_hz with +/- jitter_sec."""
        base = 1.0 / self.config.tick_hz
        jitter = self.rng.uniform(-self.config.jitter_sec, self.config.jitter_sec)
        # Keep interval safely positive
        return max(0.2, base + jitter)

    def _speed_at(self, sim_time_sec: float, curvature: float, dt: float) -> float:
        # 1. Startup 10-second smooth S-curve acceleration (0.42 -> 1.00)
        if sim_time_sec < self.STARTUP_RAMP_SEC:
            u = max(0.0, min(1.0, sim_time_sec / self.STARTUP_RAMP_SEC))
            startup_factor = 0.42 + 0.58 * (3.0 * u * u - 2.0 * u * u * u)
        else:
            startup_factor = 1.0

        # 2. Brief smooth ramp after pause->resume (0.55 -> 1.00 over 3s)
        if self._since_resume_sec < self.RESUME_RAMP_SEC:
            ur = max(0.0, min(1.0, self._since_resume_sec / self.RESUME_RAMP_SEC))
            resume_factor = 0.55 + 0.45 * (3.0 * ur * ur - 2.0 * ur * ur * ur)
        else:
            resume_factor = 1.0

        # 3. Low-frequency sine waves + 2nd-order smoothed Ornstein-Uhlenbeck random walk
        var_frac = self.config.pace_variation_pct / 100.0
        if var_frac > 0.0:
            tau_v = 26.0
            decay = math.exp(-dt / tau_v)
            sigma_v = 0.55
            self._pace_ou = (
                self._pace_ou * decay
                + sigma_v * math.sqrt(max(0.0, 1.0 - decay * decay)) * self.rng.gauss(0.0, 1.0)
            )
            alpha_p = 1.0 - math.exp(-dt / 4.5)
            self._pace_ou_smooth += alpha_p * (self._pace_ou - self._pace_ou_smooth)
            sine_wave = (
                0.60 * math.sin(2.0 * math.pi * sim_time_sec / self._sine_period_1 + self._sine_phase_1)
                + 0.40 * math.sin(2.0 * math.pi * sim_time_sec / self._sine_period_2 + self._sine_phase_2)
            )
            combined = 0.52 * sine_wave + 0.48 * self._pace_ou_smooth
            # Soft-clamp inside [-var_frac, +var_frac]
            pace_mod = 1.0 + var_frac * math.tanh(combined)
        else:
            pace_mod = 1.0

        # 4. Gentle corner slow-down proportional to smoothed curvature (standard 36.5m radius => kappa ~0.0274)
        curve_intensity = min(1.0, abs(curvature) / 0.032)
        bend_factor = 1.0 - 0.045 * curve_intensity

        return max(0.4, self.base_speed_mps * startup_factor * resume_factor * pace_mod * bend_factor)

    def _update_drift(self, dt: float, current_lap_idx: int) -> float:
        if current_lap_idx != self._last_lap_idx:
            self._last_lap_idx = current_lap_idx
            self._lane_target = self._sample_lap_lane_bias(prev=self._lane_target)

        # Smoothly transition lane bias over ~14 seconds
        alpha_lane = 1.0 - math.exp(-dt / 14.0)
        self._lane_bias += alpha_lane * (self._lane_target - self._lane_bias)

        # Smooth OU process + low-pass filter so GPS drift has realistic inertia (no jagged zigzags)
        tau_ou = 11.0
        decay = math.exp(-dt / tau_ou)
        self._gps_ou = (
            self._gps_ou * decay
            + 0.72 * math.sqrt(max(0.0, 1.0 - decay * decay)) * self.rng.gauss(0.0, 1.0)
        )
        alpha_lp = 1.0 - math.exp(-dt / 3.5)
        self._gps_filtered += alpha_lp * (self._gps_ou - self._gps_filtered)

        self._normal_drift_m = self._compute_bounded_drift()
        return self._normal_drift_m

    def initial_frame(self) -> EngineStepResult:
        """Emit the starting coordinate at t=0 before the first interval elapses."""
        sample = self.spline.sample(0.0)
        px = sample.x + self._normal_drift_m * sample.nx
        py = sample.y + self._normal_drift_m * sample.ny
        self._prev_x, self._prev_y = px, py
        wgs, gcj = self.spline.local_to_wgs84_and_gcj02(px, py)
        heading = (90.0 - math.degrees(math.atan2(sample.ty, sample.tx))) % 360.0

        init_speed = self.base_speed_mps * 0.42
        frame = TelemetryFrame(
            state="running",
            dry_run=self.config.dry_run,
            device_udid=self.config.device_udid,
            tick=0,
            elapsed_sec=0.0,
            eta_sec=round(self.target_distance_m / max(self.base_speed_mps, 0.1), 1),
            lap_length_m=round(self.lap_length_m, 2),
            target_distance_m=round(self.target_distance_m, 2),
            target_laps=round(self.target_laps, 3),
            distance_m=0.0,
            current_lap=0.0,
            completed_laps=0,
            progress_pct=0.0,
            speed_mps=round(init_speed, 3),
            instant_pace_sec_per_km=round(1000.0 / init_speed, 1),
            avg_pace_sec_per_km=round(self.config.base_pace_sec_per_km, 1),
            normal_drift_m=round(self._normal_drift_m, 3),
            curvature=round(sample.curvature, 5),
            in_bend=abs(sample.curvature) > 0.012,
            interval_sec=round(1.0 / self.config.tick_hz, 3),
            gcj02=[round(gcj[0], 7), round(gcj[1], 7)],
            wgs84=[round(wgs[0], 7), round(wgs[1], 7)],
            heading_deg=round(heading, 1),
            speed_multiplier=self.speed_multiplier,
            message="已开始模拟（起步缓慢加速中）",
        )
        return EngineStepResult(telemetry=frame, wgs84=wgs, gcj02=gcj, completed=False)

    def step(self, real_dt_sec: float) -> EngineStepResult:
        """Advance simulation by ``real_dt_sec`` seconds (scaled by speed_multiplier in Dry-Run)."""
        dt = max(0.05, real_dt_sec) * self.speed_multiplier
        self.tick_count += 1
        self.elapsed_sec += dt
        self._since_resume_sec += dt

        curr_sample = self.spline.sample(self.arc_s)
        speed_mps = self._speed_at(self.elapsed_sec, curr_sample.curvature, dt)

        # Advance arc-length along track
        ds = speed_mps * dt
        effective_dt = dt
        remaining_m = max(0.0, self.target_distance_m - self.distance_m)
        if ds >= remaining_m and remaining_m > 0.0:
            ds = remaining_m
            effective_dt = max(0.05, ds / max(speed_mps, 0.3))
            # Re-align elapsed_sec to exact arrival time on the final partial step
            self.elapsed_sec -= (dt - effective_dt)

        self.arc_s += ds
        new_sample = self.spline.sample(self.arc_s)

        completed_laps = int(self.arc_s // self.lap_length_m)
        drift_m = self._update_drift(effective_dt, completed_laps)

        px = new_sample.x + drift_m * new_sample.nx
        py = new_sample.y + drift_m * new_sample.ny
        step_dist_m = math.hypot(px - self._prev_x, py - self._prev_y)
        self._prev_x, self._prev_y = px, py

        # Use centerline progression blended gently with drifted path length so lap counts match cleanly
        self.distance_m += ds
        effective_speed = max(0.3, (0.75 * ds + 0.25 * step_dist_m) / effective_dt)
        instant_pace = 1000.0 / effective_speed
        avg_pace = (
            (self.elapsed_sec / (self.distance_m / 1000.0))
            if self.distance_m > 1.0
            else self.config.base_pace_sec_per_km
        )

        remaining_after = max(0.0, self.target_distance_m - self.distance_m)
        # Estimate ETA using average pace after warmup, blended with base speed early on
        est_speed = (
            (self.distance_m / self.elapsed_sec)
            if self.elapsed_sec > 20.0 and self.distance_m > 20.0
            else self.base_speed_mps
        )
        eta_sec = remaining_after / max(est_speed, 0.3)

        wgs, gcj = self.spline.local_to_wgs84_and_gcj02(px, py)
        heading = (90.0 - math.degrees(math.atan2(new_sample.ty, new_sample.tx))) % 360.0
        completed = remaining_after <= 0.15

        current_lap_float = self.distance_m / self.lap_length_m
        progress_pct = min(100.0, (self.distance_m / max(self.target_distance_m, 1.0)) * 100.0)
        in_bend = abs(new_sample.curvature) > 0.012

        if completed:
            msg = "已达到目标距离，模拟完成"
        elif self.elapsed_sec < self.STARTUP_RAMP_SEC:
            msg = f"起步平滑加速中（{self.elapsed_sec:.0f}/{self.STARTUP_RAMP_SEC:.0f}s）"
        elif in_bend:
            msg = "弯道巡航（轻微降速）"
        else:
            msg = "直道巡航"

        frame = TelemetryFrame(
            state="completed" if completed else "running",
            dry_run=self.config.dry_run,
            device_udid=self.config.device_udid,
            tick=self.tick_count,
            elapsed_sec=round(self.elapsed_sec, 2),
            eta_sec=round(eta_sec, 1),
            lap_length_m=round(self.lap_length_m, 2),
            target_distance_m=round(self.target_distance_m, 2),
            target_laps=round(self.target_laps, 3),
            distance_m=round(self.distance_m, 2),
            current_lap=round(current_lap_float, 3),
            completed_laps=int(current_lap_float),
            progress_pct=round(progress_pct, 2),
            speed_mps=round(effective_speed, 3),
            instant_pace_sec_per_km=round(instant_pace, 1),
            avg_pace_sec_per_km=round(avg_pace, 1),
            normal_drift_m=round(drift_m, 3),
            curvature=round(new_sample.curvature, 5),
            in_bend=in_bend,
            interval_sec=round(real_dt_sec, 3),
            gcj02=[round(gcj[0], 7), round(gcj[1], 7)],
            wgs84=[round(wgs[0], 7), round(wgs[1], 7)],
            heading_deg=round(heading, 1),
            speed_multiplier=self.speed_multiplier,
            message=msg,
        )
        return EngineStepResult(telemetry=frame, wgs84=wgs, gcj02=gcj, completed=completed)

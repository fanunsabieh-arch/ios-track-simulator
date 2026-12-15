"""Pydantic models for API requests, responses, presets, and real-time telemetry."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator


class PointGCJ(BaseModel):
    lat: float = Field(..., ge=-90.0, le=90.0)
    lon: float = Field(..., ge=-180.0, le=180.0)


class TrackPreviewRequest(BaseModel):
    points: list[list[float]] = Field(..., min_length=3, description="List of [lat, lon] in GCJ-02")
    reverse: bool = False

    @field_validator("points")
    @classmethod
    def validate_points(cls, v: list[list[float]]) -> list[list[float]]:
        for pt in v:
            if len(pt) != 2:
                raise ValueError("每个坐标点必须是 [lat, lon] 二元组")
            if not (-90.0 <= pt[0] <= 90.0 and -180.0 <= pt[1] <= 180.0):
                raise ValueError("经纬度超出合法范围")
        return v


class TrackPreviewResponse(BaseModel):
    lap_length_m: float
    polygon_length_m: float
    direction: Literal["ccw", "cw"]
    spline_points: list[list[float]]


class PresetCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    description: str = Field(default="", max_length=200)
    points: list[list[float]] = Field(..., min_length=3)

    @field_validator("points")
    @classmethod
    def validate_points(cls, v: list[list[float]]) -> list[list[float]]:
        for pt in v:
            if len(pt) != 2:
                raise ValueError("每个坐标点必须是 [lat, lon] 二元组")
        return v


class PresetItem(BaseModel):
    id: str
    name: str
    description: str = ""
    points: list[list[float]]
    lap_length_m: float
    created_at: str
    builtin: bool = False


class SimulationConfig(BaseModel):
    points: list[list[float]] = Field(..., min_length=3)
    target_mode: Literal["distance", "laps"] = "distance"
    target_distance_km: float = Field(default=2.0, gt=0.05, le=100.0)
    target_laps: float = Field(default=5.0, gt=0.1, le=250.0)
    base_pace_sec_per_km: float = Field(default=330.0, ge=150.0, le=900.0)
    pace_variation_pct: float = Field(default=6.0, ge=0.0, le=25.0)
    drift_radius_m: float = Field(default=1.6, ge=0.0, le=5.0)
    tick_hz: float = Field(default=1.0, ge=0.5, le=2.0)
    jitter_sec: float = Field(default=0.08, ge=0.0, le=0.25)
    reverse: bool = False
    dry_run: bool = True
    device_udid: Optional[str] = None
    speed_multiplier: float = Field(default=1.0, ge=1.0, le=20.0)
    seed: Optional[int] = None

    @field_validator("points")
    @classmethod
    def validate_points(cls, v: list[list[float]]) -> list[list[float]]:
        for pt in v:
            if len(pt) != 2:
                raise ValueError("每个坐标点必须是 [lat, lon] 二元组")
        return v


class DeviceInfo(BaseModel):
    udid: str
    name: str = "iPhone"
    product_type: str = ""
    product_version: str = ""
    connection: Literal["tunneld", "usb"]
    tunnel_ready: bool = False
    developer_mode: Optional[bool] = None
    note: str = ""


class DeviceStatusResponse(BaseModel):
    tunneld_running: bool
    tunneld_address: str
    tunneld_error: Optional[str] = None
    devices: list[DeviceInfo] = Field(default_factory=list)
    active_session_udid: Optional[str] = None
    platform: str
    tunneld_command: str
    guidance: list[str] = Field(default_factory=list)


class CoordinateCheckRequest(BaseModel):
    lat: float = Field(..., ge=-90.0, le=90.0)
    lon: float = Field(..., ge=-180.0, le=180.0)


class CoordinateCheckResponse(BaseModel):
    input_gcj02: list[float]
    output_wgs84: list[float]
    roundtrip_gcj02: list[float]
    offset_meters: float
    roundtrip_error_meters: float


class TelemetryFrame(BaseModel):
    state: Literal["idle", "running", "paused", "completed", "stopped", "error"]
    dry_run: bool
    device_udid: Optional[str] = None
    tick: int = 0
    elapsed_sec: float = 0.0
    eta_sec: float = 0.0
    lap_length_m: float = 0.0
    target_distance_m: float = 0.0
    target_laps: float = 0.0
    distance_m: float = 0.0
    current_lap: float = 0.0
    completed_laps: int = 0
    progress_pct: float = 0.0
    speed_mps: float = 0.0
    instant_pace_sec_per_km: float = 0.0
    avg_pace_sec_per_km: float = 0.0
    normal_drift_m: float = 0.0
    curvature: float = 0.0
    in_bend: bool = False
    interval_sec: float = 1.0
    gcj02: Optional[list[float]] = None
    wgs84: Optional[list[float]] = None
    heading_deg: float = 0.0
    speed_multiplier: float = 1.0
    message: str = ""

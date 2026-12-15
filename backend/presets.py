"""Local JSON route preset management with built-in standard 400m athletics track templates."""

from __future__ import annotations

import json
import math
import uuid
from datetime import datetime, timezone
from pathlib import Path

from backend.coords import LocalProjection, gcj02_to_wgs84, wgs84_to_gcj02
from backend.models import PresetCreate, PresetItem
from backend.spline import ClosedTrackSpline


def _generate_standard_400m_track_gcj02(
    center_gcj_lat: float,
    center_gcj_lon: float,
    *,
    azimuth_deg: float = 0.0,
    straight_m: float = 84.39,
    radius_m: float = 36.8,
) -> list[list[float]]:
    """Generate 12 accurate GCJ-02 control points around a standard 400m track (counter-clockwise).

    IAAF standard 400m lane 1 running line: two 84.39m straights + two 36.8m radius semicircles.
    """
    ref_wgs_lat, ref_wgs_lon = gcj02_to_wgs84(center_gcj_lat, center_gcj_lon)
    proj = LocalProjection.from_wgs84(ref_wgs_lat, ref_wgs_lon)
    half_s = straight_m * 0.5
    rad_az = math.radians(azimuth_deg)
    cos_a = math.cos(rad_az)
    sin_a = math.sin(rad_az)

    # Track coordinates in local frame (u = east-west across width, v = north-south along straight)
    # Counter-clockwise: right straight going north -> top bend -> left straight going south -> bottom bend
    raw_uv: list[tuple[float, float]] = [
        (radius_m, -half_s),
        (radius_m, 0.0),
        (radius_m, half_s),
        (radius_m * math.cos(math.radians(45)), half_s + radius_m * math.sin(math.radians(45))),
        (0.0, half_s + radius_m),
        (-radius_m * math.cos(math.radians(45)), half_s + radius_m * math.sin(math.radians(45))),
        (-radius_m, half_s),
        (-radius_m, 0.0),
        (-radius_m, -half_s),
        (-radius_m * math.cos(math.radians(45)), -half_s - radius_m * math.sin(math.radians(45))),
        (0.0, -half_s - radius_m),
        (radius_m * math.cos(math.radians(45)), -half_s - radius_m * math.sin(math.radians(45))),
    ]

    points_gcj: list[list[float]] = []
    for u, v in raw_uv:
        east = u * cos_a - v * sin_a
        north = u * sin_a + v * cos_a
        wgs_lat, wgs_lon = proj.to_wgs84(east, north)
        gcj_lat, gcj_lon = wgs84_to_gcj02(wgs_lat, wgs_lon)
        points_gcj.append([round(gcj_lat, 7), round(gcj_lon, 7)])
    return points_gcj


def _default_presets() -> list[dict]:
    now_iso = datetime.now(timezone.utc).isoformat()
    specs = [
        {
            "id": "builtin-tsinghua-east",
            "name": "示例：清华大学东大操场（标准400m）",
            "description": "标准 400 米逆时针田径跑道示例，可直接用于 Dry-Run 演练或微调控制点",
            "points": _generate_standard_400m_track_gcj02(40.00568, 116.33242, azimuth_deg=0.0),
            "builtin": True,
        },
        {
            "id": "builtin-fudan-south",
            "name": "示例：复旦大学南区操场（标准400m）",
            "description": "上海标准 400 米田径场模板（逆时针环线）",
            "points": _generate_standard_400m_track_gcj02(31.29435, 121.50398, azimuth_deg=14.0),
            "builtin": True,
        },
    ]
    items: list[dict] = []
    for spec in specs:
        spline = ClosedTrackSpline([(p[0], p[1]) for p in spec["points"]])
        items.append(
            {
                "id": spec["id"],
                "name": spec["name"],
                "description": spec["description"],
                "points": spec["points"],
                "lap_length_m": round(spline.lap_length_m, 2),
                "created_at": now_iso,
                "builtin": spec["builtin"],
            }
        )
    return items


class PresetStore:
    """Thread/async-safe local JSON store for track presets."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self._write_raw(_default_presets())

    def _read_raw(self) -> list[dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
        except (OSError, json.JSONDecodeError):
            pass
        defaults = _default_presets()
        self._write_raw(defaults)
        return defaults

    def _write_raw(self, items: list[dict]) -> None:
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def list_presets(self) -> list[PresetItem]:
        return [PresetItem(**item) for item in self._read_raw()]

    def get_preset(self, preset_id: str) -> PresetItem | None:
        for item in self._read_raw():
            if item.get("id") == preset_id:
                return PresetItem(**item)
        return None

    def create_preset(self, payload: PresetCreate) -> PresetItem:
        spline = ClosedTrackSpline([(p[0], p[1]) for p in payload.points])
        item = PresetItem(
            id=f"preset-{uuid.uuid4().hex[:8]}",
            name=payload.name.strip(),
            description=payload.description.strip(),
            points=[[round(p[0], 7), round(p[1], 7)] for p in payload.points],
            lap_length_m=round(spline.lap_length_m, 2),
            created_at=datetime.now(timezone.utc).isoformat(),
            builtin=False,
        )
        items = self._read_raw()
        items.insert(0, item.model_dump())
        self._write_raw(items)
        return item

    def delete_preset(self, preset_id: str) -> bool:
        items = self._read_raw()
        filtered = [item for item in items if item.get("id") != preset_id]
        if len(filtered) == len(items):
            return False
        self._write_raw(filtered)
        return True

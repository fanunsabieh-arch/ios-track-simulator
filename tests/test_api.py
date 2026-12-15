"""Integration tests for FastAPI REST endpoints and WebSocket Dry-Run simulation."""

import time

from fastapi.testclient import TestClient

from backend.main import app


def test_health_and_coords_and_track_preview() -> None:
    with TestClient(app) as client:
        r = client.get("/api/health")
        assert r.status_code == 200
        assert r.json()["status"] == "ok"

        # Coordinate check endpoint
        rc = client.post("/api/coords/check", json={"lat": 40.00292, "lon": 116.33245})
        assert rc.status_code == 200
        cdata = rc.json()
        assert 50.0 < cdata["offset_meters"] < 800.0
        assert cdata["roundtrip_error_meters"] < 0.001

        # Built-in presets
        rp = client.get("/api/presets")
        assert rp.status_code == 200
        presets = rp.json()
        assert len(presets) >= 2
        pts = presets[0]["points"]

        # Preview spline
        rt = client.post("/api/track/preview", json={"points": pts, "reverse": False})
        assert rt.status_code == 200
        tdata = rt.json()
        assert 395.0 < tdata["lap_length_m"] < 406.0
        assert len(tdata["spline_points"]) >= 180


def test_preset_crud_roundtrip() -> None:
    with TestClient(app) as client:
        presets = client.get("/api/presets").json()
        pts = presets[0]["points"]

        created = client.post(
            "/api/presets",
            json={"name": "pytest-临时操场", "description": "自动化测试", "points": pts},
        )
        assert created.status_code == 200
        pid = created.json()["id"]

        listed_ids = [p["id"] for p in client.get("/api/presets").json()]
        assert pid in listed_ids

        deleted = client.delete(f"/api/presets/{pid}")
        assert deleted.status_code == 200
        assert deleted.json()["ok"] is True


def test_dry_run_websocket_pause_resume_stop() -> None:
    with TestClient(app) as client:
        pts = client.get("/api/presets").json()[0]["points"]

        with client.websocket_connect("/ws/telemetry") as ws:
            snap = ws.receive_json()
            assert snap["type"] == "telemetry"

            start_resp = client.post(
                "/api/simulation/start",
                json={
                    "points": pts,
                    "target_mode": "laps",
                    "target_laps": 1.0,
                    "base_pace_sec_per_km": 300.0,
                    "pace_variation_pct": 5.0,
                    "drift_radius_m": 1.5,
                    "tick_hz": 2.0,
                    "jitter_sec": 0.05,
                    "dry_run": True,
                    "speed_multiplier": 10.0,
                    "seed": 7,
                },
            )
            assert start_resp.status_code == 200

            # Receive initial + several running ticks over WebSocket
            frames = []
            deadline = time.time() + 4.0
            while len(frames) < 4 and time.time() < deadline:
                msg = ws.receive_json()
                if msg["type"] == "telemetry":
                    frames.append(msg["data"])

            assert len(frames) >= 4
            latest = frames[-1]
            assert latest["dry_run"] is True
            assert latest["distance_m"] > 0
            assert latest["gcj02"] is not None
            assert latest["wgs84"] is not None
            # GCJ-02 and WGS-84 must differ in China (proving backend conversion)
            assert latest["gcj02"] != latest["wgs84"]

            # Pause -> Resume -> Stop
            p_resp = client.post("/api/simulation/pause")
            assert p_resp.status_code == 200
            assert p_resp.json()["state"] == "paused"

            r_resp = client.post("/api/simulation/resume")
            assert r_resp.status_code == 200
            assert r_resp.json()["state"] == "running"

            s_resp = client.post("/api/simulation/stop")
            assert s_resp.status_code == 200
            assert s_resp.json()["state"] == "stopped"


def test_device_status_endpoint_graceful_without_hardware() -> None:
    with TestClient(app) as client:
        r = client.get("/api/devices/status")
        assert r.status_code == 200
        body = r.json()
        assert "tunneld_running" in body
        assert "tunneld_command" in body
        assert isinstance(body["devices"], list)

import time
from pathlib import Path

from fastapi.testclient import TestClient

from probe_auto_dload.web.app import create_app


def test_web_api_exposes_three_drivers_and_returns_field_specific_validation_errors(
    tmp_path: Path,
) -> None:
    app = create_app(runtime_dir=tmp_path / "runtime")
    with TestClient(app) as client:
        resp = client.get("/api/drivers")
        assert resp.status_code == 200
        data = resp.json()
        driver_ids = [d["driver_id"] for d in data["drivers"]]
        assert driver_ids == ["jlink", "pyocd", "openocd"]

        # Binary firmware missing start address -> 422 with field='address'
        fw = tmp_path / "boot.bin"
        fw.write_bytes(b"\x01\x02\x03\x04")
        bad_resp = client.post(
            "/api/session/validate",
            json={
                "driver_id": "jlink",
                "common": {
                    "mcu_model": "STM32F407VG",
                    "protocol": "swd",
                    "speed_khz": 4000,
                    "erase_mode": "sector",
                    "firmwares": [{"path": str(fw), "address": ""}],
                },
                "driver_config": {},
            },
        )
        assert bad_resp.status_code == 422
        assert bad_resp.json()["field"] == "address"


def test_web_upload_profile_persistence_and_simulated_batch_cycle_over_websocket(
    tmp_path: Path,
) -> None:
    app = create_app(runtime_dir=tmp_path / "runtime", sim_step_delay_sec=0.01)
    with TestClient(app) as client:
        # 1. Upload two firmware files
        up1 = client.post(
            "/api/firmwares/upload",
            files={"file": ("bootloader.bin", b"\x00\x20\x00\x20", "application/octet-stream")},
        )
        assert up1.status_code == 200
        boot_path = up1.json()["path"]
        assert Path(boot_path).is_file()

        up2 = client.post(
            "/api/firmwares/upload",
            files={"file": ("app.hex", b":00000001FF\n", "text/plain")},
        )
        assert up2.status_code == 200
        app_path = up2.json()["path"]

        job_payload = {
            "driver_id": "pyocd",
            "common": {
                "mcu_model": "STM32F407VG",
                "protocol": "swd",
                "speed_khz": 4000,
                "erase_mode": "sector",
                "firmwares": [
                    {"path": boot_path, "address": "0x08000000", "enabled": True, "label": "Boot"},
                    {"path": app_path, "address": "", "enabled": True, "label": "MainApp"},
                ],
            },
            "driver_config": {"connect_mode": "under-reset", "smart_flash": True},
            "poll_interval_sec": 0.02,
            "connect_debounce_count": 2,
            "disconnect_debounce_count": 2,
        }

        # 2. Save & list configuration profile
        save_resp = client.post(
            "/api/profiles",
            json={"name": "STM32F4-Prod", "job": job_payload},
        )
        assert save_resp.status_code == 200
        profiles = client.get("/api/profiles").json()["profiles"]
        assert any(p["name"] == "STM32F4-Prod" for p in profiles)

        # 3. Connect WebSocket & run full simulated batch cycle
        with client.websocket_connect("/ws/events") as ws:
            init_msg = ws.receive_json()
            assert init_msg["type"] == "init"
            assert init_msg["snapshot"]["phase"] == "idle"

            start_resp = client.post(
                "/api/session/start",
                json={"job": job_payload, "simulation": True},
            )
            assert start_resp.status_code == 200
            assert start_resp.json()["snapshot"]["phase"] == "waiting_connect"

            # Plug virtual MCU #1
            client.post("/api/simulation/target", json={"action": "connect", "target_id": "PCB-A1"})

            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                snap = client.get("/api/session").json()["snapshot"]
                if snap["phase"] == "waiting_disconnect" and snap["succeeded_count"] == 1:
                    break
                time.sleep(0.02)
            else:
                raise AssertionError("Did not reach waiting_disconnect after virtual MCU connect")

            # Unplug virtual MCU #1 -> returns to waiting_connect
            client.post("/api/simulation/target", json={"action": "disconnect"})
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                snap = client.get("/api/session").json()["snapshot"]
                if snap["phase"] == "waiting_connect":
                    break
                time.sleep(0.02)
            else:
                raise AssertionError(
                    "Did not return to waiting_connect after virtual MCU disconnect"
                )

            stop_resp = client.post("/api/session/stop")
            assert stop_resp.status_code == 200
            assert stop_resp.json()["snapshot"]["phase"] == "idle"


def test_local_filesystem_list_endpoint_browses_directory(tmp_path: Path) -> None:
    (tmp_path / "sub_dir").mkdir()
    (tmp_path / "firmware.bin").write_bytes(b"\x11\x22")
    (tmp_path / "readme.xyz").write_text("ignored_or_listed", encoding="utf-8")

    app = create_app(runtime_dir=tmp_path / "runtime")
    with TestClient(app) as client:
        res = client.get("/api/fs/list", params={"path": str(tmp_path)})
        assert res.status_code == 200
        entries = res.json()["entries"]
        names = [e["name"] for e in entries]
        assert "sub_dir" in names
        assert "firmware.bin" in names

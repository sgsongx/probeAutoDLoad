import socket
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from probe_auto_dload.__main__ import PortBindError, bind_server_socket
from probe_auto_dload.__main__ import main as cli_main
from probe_auto_dload.drivers import create_default_registry
from probe_auto_dload.drivers.base import (
    CommandResult,
    DriverExecutionError,
    SubprocessCommandRunner,
    decode_subprocess_output,
)
from probe_auto_dload.drivers.jlink import JLinkDriver, discover_jlink_executable
from probe_auto_dload.drivers.openocd import OpenOcdDriver
from probe_auto_dload.drivers.pyocd_driver import PyOcdDriver
from probe_auto_dload.models import CommonConfig, ConfigValidationError
from probe_auto_dload.web.app import create_app


class _FailingCliRunner:
    def __init__(self, stdout: str = "", stderr: str = "Error: operation aborted") -> None:
        self.stdout = stdout
        self.stderr = stderr

    def run(self, args: list[str], *, timeout_sec: float = 60.0) -> CommandResult:
        return CommandResult(returncode=1, stdout=self.stdout, stderr=self.stderr)


class _FailingPyLinkHandle:
    def open(self, serial_no: int | None = None, ip_addr: str | None = None) -> None:
        return None

    def set_tif(self, interface: int) -> bool:
        return True

    def exec_command(self, cmd: str) -> int:
        return 0

    def connect(self, chip_name: str, speed: int | str = "auto", verbose: bool = False) -> None:
        return None

    def flash_file(self, path: str, addr: int, **kwargs: Any) -> int:
        raise RuntimeError("Flash sector program failed")

    def close(self) -> None:
        return None


class _FailingPyOcdGateway:
    def probe(
        self, *, unique_id: str | None, options: dict[str, Any]
    ) -> tuple[bool, str, str | None]:
        return False, "No target", None

    def flash(self, **kwargs: Any) -> None:
        raise RuntimeError("SWD transfer fault during commit")


def test_subprocess_command_runner_executes_real_command_and_handles_missing_or_timeout() -> None:
    runner = SubprocessCommandRunner()
    ok = runner.run([sys.executable, "-c", "print('probe_ok')"], timeout_sec=5.0)
    assert ok.returncode == 0
    assert "probe_ok" in ok.combined_output

    with pytest.raises(DriverExecutionError, match="Executable not found"):
        runner.run(["__nonexistent_probe_binary_xyz__"], timeout_sec=2.0)

    with pytest.raises(DriverExecutionError, match="timed out"):
        runner.run([sys.executable, "-c", "import time; time.sleep(2)"], timeout_sec=0.1)


def test_decode_subprocess_output_handles_utf8_and_windows_gbk_without_mojibake() -> None:
    utf8_text = "批量自动烧录正常\n"
    assert decode_subprocess_output(utf8_text.encode("utf-8")) == utf8_text

    gbk_bytes = "使用 --help 可列出可能的选项\r\n".encode("gbk")
    decoded = decode_subprocess_output(gbk_bytes)
    if sys.platform == "win32":
        assert decoded == "使用 --help 可列出可能的选项\n"
        assert "\ufffd" not in decoded

        runner = SubprocessCommandRunner()
        res = runner.run(
            [
                sys.executable,
                "-c",
                "import sys; sys.stdout.buffer.write('使用 --help 可列出可能的选项\\r\\n'.encode('gbk'))",
            ],
            timeout_sec=5.0,
        )
        assert res.returncode == 0
        assert res.combined_output == "使用 --help 可列出可能的选项"
        assert "\ufffd" not in res.combined_output


def test_default_registry_contains_exact_three_production_drivers() -> None:
    reg = create_default_registry()
    ids = [d.driver_id for d in reg.list_drivers()]
    assert ids == ["jlink", "pyocd", "openocd"]


def test_jlink_failure_paths_and_directory_discovery(tmp_path: Path) -> None:
    fake_dir = tmp_path / "SEGGER_Fake"
    fake_dir.mkdir()
    fake_exe = fake_dir / "JLink.exe"
    fake_exe.write_bytes(b"MZ")
    assert discover_jlink_executable(str(fake_dir)) == str(fake_exe)

    fw = tmp_path / "app.bin"
    fw.write_bytes(b"\x01\x02")
    common = CommonConfig.from_dict(
        {
            "mcu_model": "STM32F103C8",
            "protocol": "jtag",
            "speed_khz": 2000,
            "erase_mode": "none",
            "firmwares": [{"path": str(fw), "address": "0x08000000"}],
        },
        check_files_exist=True,
    )

    # CLI flash failure
    cli_runner = _FailingCliRunner(stdout="Error: Programming failed @ address 0x08000000\n")
    drv_cli = JLinkDriver(command_runner=cli_runner, executable_finder=lambda _: str(fake_exe))
    res_cli = drv_cli.erase_and_flash(common, {"backend": "jlink_exe", "ip_addr": "127.0.0.1"})
    assert res_cli.success is False
    assert "failed" in res_cli.message.lower()

    # pylink flash failure
    drv_sdk = JLinkDriver(pylink_factory=lambda _: _FailingPyLinkHandle())
    res_sdk = drv_sdk.erase_and_flash(
        common, {"backend": "pylink", "extra_commands": "SetResetType 0"}
    )
    assert res_sdk.success is False
    assert "failed" in res_sdk.message.lower()


def test_pyocd_validation_and_failure_paths(tmp_path: Path) -> None:
    fw = tmp_path / "app.hex"
    fw.write_text(":00000001FF\n", encoding="utf-8")
    common = CommonConfig.from_dict(
        {
            "mcu_model": "STM32F407VG",
            "protocol": "swd",
            "speed_khz": 4000,
            "erase_mode": "none",
            "firmwares": [{"path": str(fw)}],
        },
        check_files_exist=True,
    )

    drv_api = PyOcdDriver(api_gateway=_FailingPyOcdGateway())
    with pytest.raises(ConfigValidationError, match="pack_path"):
        drv_api.validate_driver_config(
            common, {"pack_path": str(tmp_path / "missing.pack")}, check_files_exist=True
        )
    with pytest.raises(ConfigValidationError, match="extra_options"):
        drv_api.validate_driver_config(
            common, {"extra_options": "invalid_line_without_equals"}, check_files_exist=True
        )

    res_api = drv_api.erase_and_flash(common, {"backend": "python_api"})
    assert res_api.success is False
    assert "fault" in res_api.message.lower()

    drv_cli = PyOcdDriver(
        command_runner=_FailingCliRunner(stderr="CRITICAL: Flash programming error"),
        executable_finder=lambda _: "pyocd",
    )
    assert drv_cli.probe_target(common, {"backend": "pyocd_cli"}).connected is False
    res_cli = drv_cli.erase_and_flash(
        common, {"backend": "pyocd_cli", "trust_crc": True, "extra_options": "# comment\na=1"}
    )
    assert res_cli.success is False


def test_openocd_disconnect_none_erase_and_flash_failure(tmp_path: Path) -> None:
    fw = tmp_path / "app.hex"
    fw.write_text(":00000001FF\n", encoding="utf-8")
    common = CommonConfig.from_dict(
        {
            "mcu_model": "STM32F103C8",
            "protocol": "swd",
            "speed_khz": 1000,
            "erase_mode": "none",
            "firmwares": [{"path": str(fw)}],
        },
        check_files_exist=True,
    )

    runner_absent = _FailingCliRunner(stderr="Error: Error connecting DP: cannot read IDR\n")
    drv_absent = OpenOcdDriver(command_runner=runner_absent, executable_finder=lambda _: "openocd")
    assert drv_absent.probe_target(common, {"reset_config": "srst_only"}).connected is False

    runner_fail = _FailingCliRunner(stderr="Error: flash write algorithm aborted by target\n")
    drv_fail = OpenOcdDriver(command_runner=runner_fail, executable_finder=lambda _: "openocd")
    res = drv_fail.erase_and_flash(
        common, {"reset_config": "srst_only", "extra_commands": "adapter srst delay 100"}
    )
    assert res.success is False
    assert "aborted" in res.message.lower()


def test_web_api_edge_routes_and_cli_help(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as exc_info:
        cli_main(["--help"])
    assert exc_info.value.code == 0

    app = create_app(runtime_dir=tmp_path / "rt", sim_step_delay_sec=0.01)
    with TestClient(app) as client:
        # Index HTML served
        idx = client.get("/")
        assert idx.status_code == 200
        assert "ProbeAutoDLoad" in idx.text

        # Root drives listing & 404 nonexistent directory
        assert client.get("/api/fs/list").status_code == 200
        assert (
            client.get("/api/fs/list", params={"path": str(tmp_path / "no_such_dir")}).status_code
            == 404
        )

        # Bad simulation action -> 400
        assert client.post("/api/simulation/target", json={"action": "explode"}).status_code == 400

        # Profile save validation & delete
        assert client.post("/api/profiles", json={"name": "", "job": {}}).status_code == 422
        fw = tmp_path / "fw.hex"
        fw.write_text(":00000001FF\n", encoding="utf-8")
        job = {
            "driver_id": "openocd",
            "common": {
                "mcu_model": "STM32F407VG",
                "protocol": "swd",
                "speed_khz": 4000,
                "erase_mode": "sector",
                "firmwares": [{"path": str(fw)}],
            },
            "driver_config": {},
            "poll_interval_sec": 0.02,
        }
        assert (
            client.post("/api/profiles", json={"name": "TmpPreset", "job": job}).status_code == 200
        )
        assert client.delete("/api/profiles/TmpPreset").json()["deleted"] is True

        # Double start returns 409 conflict, reset-stats & stop succeed
        assert (
            client.post("/api/session/start", json={"job": job, "simulation": True}).status_code
            == 200
        )
        assert (
            client.post("/api/session/start", json={"job": job, "simulation": True}).status_code
            == 409
        )
        assert client.post("/api/session/stop").status_code == 200
        assert client.post("/api/session/reset-stats").status_code == 200


def test_bind_server_socket_falls_back_on_occupied_or_winerror_10013_excluded_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Real OS socket contention: occupy a localhost port, verify automatic fallback to next free port
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        blocker.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    occupied_port = int(blocker.getsockname()[1])
    try:
        sock, actual_port, notice = bind_server_socket(
            "127.0.0.1", occupied_port, strict_port=False
        )
        try:
            assert actual_port != occupied_port
            assert actual_port > 0
            assert notice is not None and str(occupied_port) in notice
        finally:
            sock.close()

        with pytest.raises(PortBindError, match=str(occupied_port)):
            bind_server_socket("127.0.0.1", occupied_port, strict_port=True)
    finally:
        blocker.close()

    # 2. Simulated Windows Hyper-V / WinNAT excluded port block (Errno 13 / WinError 10013 on 8763..8780)
    import probe_auto_dload.__main__ as main_mod

    real_try_bind = main_mod._try_bind_single_port

    def fake_excluded_range(host: str, port: int) -> tuple[socket.socket, int]:
        if 8763 <= port <= 8780:
            err = PermissionError(13, "以一种访问权限不允许的方式做了一个访问套接字的尝试。")
            err.winerror = 10013  # type: ignore[attr-defined]
            raise err
        return real_try_bind(host, port)

    monkeypatch.setattr(main_mod, "_try_bind_single_port", fake_excluded_range)

    sock2, resolved_port, notice2 = bind_server_socket("127.0.0.1", 8763, strict_port=False)
    try:
        assert resolved_port >= 8781
        assert notice2 is not None
        assert "8763" in notice2
    finally:
        sock2.close()

    with pytest.raises(PortBindError, match="Hyper-V|WinNAT|保留|10013"):
        bind_server_socket("127.0.0.1", 8763, strict_port=True)

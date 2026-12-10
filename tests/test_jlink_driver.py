from pathlib import Path
from typing import Any

from probe_auto_dload.drivers.base import CommandResult
from probe_auto_dload.drivers.jlink import JLinkDriver
from probe_auto_dload.models import CommonConfig
from probe_auto_dload.registry import DriverRegistry


class FakeJLinkCommanderRunner:
    """System-boundary fake capturing JLink.exe CLI invocations and script contents."""

    def __init__(self, *, should_connect: bool = True, fail_flash: bool = False) -> None:
        self.should_connect = should_connect
        self.fail_flash = fail_flash
        self.calls: list[dict[str, Any]] = []

    def run(self, args: list[str], *, timeout_sec: float = 60.0) -> CommandResult:
        script_content = ""
        if "-CommandFile" in args:
            idx = args.index("-CommandFile")
            script_path = Path(args[idx + 1])
            script_content = script_path.read_text(encoding="utf-8")
        self.calls.append({"args": list(args), "script": script_content, "timeout": timeout_sec})

        if not self.should_connect:
            return CommandResult(
                returncode=1,
                stdout="Connecting to target via SWD\nCannot connect to target.\n",
                stderr="",
            )
        if "EnableFlashDLVerify" in script_content:
            return CommandResult(
                returncode=0,
                stdout=(
                    "J-Link>exec EnableFlashDLVerify = 1\n"
                    "ERROR: Unknown command\n"
                    "Downloading file...\n"
                    "O.K.\n"
                    "OnDisconnectTarget() end - Took 632us\n"
                ),
                stderr="",
            )
        if self.fail_flash and ("loadbin" in script_content or "loadfile" in script_content):
            return CommandResult(
                returncode=1,
                stdout=(
                    "Downloading file...\n"
                    "Error: Programming failed @ address 0x08000000\n"
                    "OnDisconnectTarget() end - Took 510us\n"
                ),
                stderr="",
            )
        return CommandResult(
            returncode=0,
            stdout="Found SW-DP with ID 0x2BA01477\nCortex-M4 identified.\nO.K.\n",
            stderr="",
        )


class FakePyLinkHandle:
    """System-boundary fake representing third-party pylink.JLink C-DLL handle."""

    def __init__(self, state: dict[str, Any]) -> None:
        self._state = state
        self._opened = False
        self._connected = False

    def open(self, serial_no: int | None = None, ip_addr: str | None = None) -> None:
        self._opened = True
        self._state["events"].append(("open", serial_no, ip_addr))

    def power_on(self) -> None:
        self._state["events"].append(("power_on",))

    def power_off(self) -> None:
        self._state["events"].append(("power_off",))

    def set_tif(self, interface: int) -> bool:
        self._state["events"].append(("set_tif", interface))
        return True

    def exec_command(self, cmd: str) -> int:
        self._state["events"].append(("exec_command", cmd))
        return 0

    def connect(self, chip_name: str, speed: int | str = "auto", verbose: bool = False) -> None:
        self._state["events"].append(("connect", chip_name, speed))
        if not self._state.get("target_present", True):
            raise RuntimeError("Could not connect to target MCU")
        self._connected = True

    def target_connected(self) -> bool:
        return self._connected and bool(self._state.get("target_present", True))

    def core_id(self) -> int:
        return 0x2BA01477 if self._state.get("target_present", True) else 0

    def erase(self) -> int:
        self._state["events"].append(("erase",))
        return 131072

    def flash_file(
        self, path: str, addr: int, on_progress: Any = None, power_on: bool = False
    ) -> int:
        self._state["events"].append(("flash_file", path, addr))
        if self._state.get("fail_flash", False):
            raise RuntimeError("Flash verification failed at sector 2")
        return 4096

    def reset(self, ms: int = 0, halt: bool = True) -> int:
        self._state["events"].append(("reset", ms, halt))
        return 0

    def close(self) -> None:
        self._opened = False
        self._connected = False
        self._state["events"].append(("close",))


def _build_multi_fw_common(tmp_path: Path, erase_mode: str = "chip") -> CommonConfig:
    boot = tmp_path / "boot.bin"
    app = tmp_path / "app.bin"
    cfg_hex = tmp_path / "calib.hex"
    boot.write_bytes(b"\x00\x01\x02\x03")
    app.write_bytes(b"\x10\x20\x30\x40")
    cfg_hex.write_text(":00000001FF\n", encoding="utf-8")
    return CommonConfig.from_dict(
        {
            "mcu_model": "STM32F407VG",
            "protocol": "swd",
            "speed_khz": 4000,
            "erase_mode": erase_mode,
            "firmwares": [
                {"path": str(boot), "address": "0x08000000", "enabled": True},
                {"path": str(app), "address": "0x08008000", "enabled": True},
                {"path": str(cfg_hex), "enabled": True},
            ],
        },
        check_files_exist=True,
    )


def test_jlink_cli_backend_probes_target_and_flashes_multiple_firmwares(tmp_path: Path) -> None:
    runner = FakeJLinkCommanderRunner(should_connect=True)
    driver = JLinkDriver(command_runner=runner, executable_finder=lambda _: "C:/SEGGER/JLink.exe")
    registry = DriverRegistry()
    registry.register(driver)

    common = _build_multi_fw_common(tmp_path, erase_mode="chip")
    cfg = registry.normalize_driver_config(
        driver,
        {
            "backend": "jlink_exe",
            "serial_no": "987654321",
            "power_target": True,
            "verify_after_flash": True,
            "reset_after_flash": True,
        },
    )

    presence = driver.probe_target(common, cfg)
    assert presence.connected is True
    assert "0x2BA01477" in (presence.target_id or presence.detail)
    assert "-NoGui" in runner.calls[0]["args"]
    assert "-USB" in runner.calls[0]["args"]
    assert "987654321" in runner.calls[0]["args"]

    logs: list[str] = []
    result = driver.erase_and_flash(common, cfg, emit_log=logs.append)
    assert result.success is True
    assert result.erased is True
    assert len(result.flashed_files) == 3

    flash_script = runner.calls[1]["script"]
    assert "power on" in flash_script
    assert "si SWD" in flash_script
    assert "speed 4000" in flash_script
    assert "device STM32F407VG" in flash_script
    assert "\nerase\n" in f"\n{flash_script}\n"
    assert "0x08000000" in flash_script
    assert "0x08008000" in flash_script
    assert "calib.hex" in flash_script
    assert "\nr\n" in f"\n{flash_script}\n"
    assert "\ng\n" in f"\n{flash_script}\n"


def test_jlink_cli_backend_reports_target_disconnected_when_mcu_absent(tmp_path: Path) -> None:
    runner = FakeJLinkCommanderRunner(should_connect=False)
    driver = JLinkDriver(command_runner=runner, executable_finder=lambda _: "C:/SEGGER/JLink.exe")
    registry = DriverRegistry()
    registry.register(driver)

    common = _build_multi_fw_common(tmp_path, erase_mode="sector")
    cfg = registry.normalize_driver_config(driver, {"backend": "jlink_exe"})

    presence = driver.probe_target(common, cfg)
    assert presence.connected is False
    assert "Cannot connect" in presence.detail


def test_jlink_pylink_sdk_backend_closes_handle_each_cycle_and_respects_sector_vs_chip_erase(
    tmp_path: Path,
) -> None:
    state: dict[str, Any] = {"target_present": True, "events": []}
    driver = JLinkDriver(pylink_factory=lambda _dll_path: FakePyLinkHandle(state))
    registry = DriverRegistry()
    registry.register(driver)

    common_sector = _build_multi_fw_common(tmp_path, erase_mode="sector")
    cfg = registry.normalize_driver_config(
        driver,
        {
            "backend": "pylink",
            "serial_no": "123456",
            "power_target": True,
            "reset_after_flash": True,
        },
    )

    assert driver.probe_target(common_sector, cfg).connected is True
    # Ensure handle was closed so subsequent disconnect probe won't read stale cached DLL state
    assert state["events"][-1] == ("close",)

    # Unplug target MCU -> next probe must immediately detect disconnection
    state["target_present"] = False
    assert driver.probe_target(common_sector, cfg).connected is False
    assert state["events"][-1] == ("close",)

    # Plug back in and flash in SECTOR mode (must NOT invoke full-chip erase())
    state["target_present"] = True
    state["events"].clear()
    res = driver.erase_and_flash(common_sector, cfg)
    assert res.success is True
    event_names = [e[0] for e in state["events"]]
    assert "erase" not in event_names
    assert event_names.count("flash_file") == 3
    assert ("reset", 10, False) in state["events"]
    assert event_names[-1] == "close"


def test_jlink_hex_with_leftover_address_omits_bin_only_addr_and_reports_real_error_line(
    tmp_path: Path,
) -> None:
    led_hex = tmp_path / "LED.hex"
    led_hex.write_text(":020000040800F2\n:00000001FF\n", encoding="utf-8")
    common = CommonConfig.from_dict(
        {
            "mcu_model": "STM32F103ZE",
            "protocol": "swd",
            "speed_khz": 4000,
            "erase_mode": "sector",
            "firmwares": [
                {"path": str(led_hex), "address": "0x08000000", "enabled": True},
            ],
        },
        check_files_exist=True,
    )

    runner = FakeJLinkCommanderRunner(should_connect=True)
    driver = JLinkDriver(command_runner=runner, executable_finder=lambda _: "C:/SEGGER/JLink.exe")
    registry = DriverRegistry()
    registry.register(driver)
    cfg = registry.normalize_driver_config(
        driver, {"backend": "jlink_exe", "verify_after_flash": True}
    )

    res = driver.erase_and_flash(common, cfg)
    assert res.success is True
    script = runner.calls[0]["script"]
    assert "exec SetVerifyDownload = 1" in script
    assert "EnableFlashDLVerify" not in script
    # JLink LoadFile <Addr> is (.bin only); .hex must NOT receive ", 0x08000000"
    assert f'loadfile "{led_hex}"\n' in script

    # When a real flash error occurs, message must report the Error line, not OnDisconnectTarget()
    fail_runner = FakeJLinkCommanderRunner(should_connect=True, fail_flash=True)
    fail_driver = JLinkDriver(
        command_runner=fail_runner, executable_finder=lambda _: "C:/SEGGER/JLink.exe"
    )
    fail_res = fail_driver.erase_and_flash(common, cfg)
    assert fail_res.success is False
    assert "Programming failed @ address 0x08000000" in fail_res.message
    assert "OnDisconnectTarget" not in fail_res.message

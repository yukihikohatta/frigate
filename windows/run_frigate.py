"""Run Frigate, go2rtc and the web gateway in a Windows console."""

import argparse
import os
import signal
import socket
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path

WINDOWS_DIR = Path(__file__).resolve().parent
ROOT = WINDOWS_DIR.parent
RUNTIME = WINDOWS_DIR / ".runtime"
WEB = ROOT / "web" / "dist"


def port_available(port: int) -> bool:
    """Check an IPv4 loopback listener without taking over an existing socket."""
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
        return True


def check_ports(internal_port: int, external_port: int) -> None:
    """Fail before starting services if a required TCP listener is in use."""
    ipc_start = int(os.environ.get("FRIGATE_IPC_PORT_BASE", "58971"))
    ports = [
        1984, 5001, 5002, 8082, 8554, 8555, internal_port, external_port,
        *range(ipc_start, ipc_start + 7),
    ]
    if len(set(ports)) != len(ports):
        raise RuntimeError("Frigate network listeners must use distinct ports")
    for port in ports:
        if not port_available(port):
            raise RuntimeError(f"TCP port {port} is already in use on loopback")


def stop_services(services: dict[str, subprocess.Popen]) -> None:
    """Give Frigate and its companion services time for an orderly shutdown."""
    import psutil

    workers = []
    for process in services.values():
        if process.poll() is None:
            with suppress(psutil.NoSuchProcess):
                workers.extend(psutil.Process(process.pid).children(recursive=True))
            with suppress(OSError):
                process.send_signal(signal.CTRL_BREAK_EVENT)

    deadline = time.monotonic() + 25
    for process in services.values():
        try:
            process.wait(max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    for worker in reversed(workers):
        with suppress(psutil.NoSuchProcess):
            worker.kill()


def wait_for_backend(services: dict[str, subprocess.Popen], stop_file: Path, data: Path) -> None:
    """Wait for FastAPI and fail promptly if the service cannot finish booting."""
    deadline = time.monotonic() + 100
    while not stop_file.exists() and time.monotonic() < deadline:
        check_services(services, data)
        try:
            with socket.create_connection(("127.0.0.1", 5001), timeout=0.5):
                return
        except OSError:
            time.sleep(0.25)
    if not stop_file.exists():
        raise RuntimeError(f"Frigate did not finish starting. See {data / 'logs/frigate/current'}")


def check_services(services: dict[str, subprocess.Popen], data: Path) -> None:
    """Report a child that stopped unexpectedly."""
    for name, process in services.items():
        if (code := process.poll()) is not None:
            raise RuntimeError(
                f"{name} exited with code {code}. See {data / 'logs' / name / 'current'}"
            )


def run_services(data: Path, stop_file: Path) -> int:
    """Supervise services and reload their configuration on a Frigate restart."""
    sys.path.insert(0, str(ROOT))
    os.environ.update(
        FRIGATE_WINDOWS_DATA_DIR=str(data),
        FRIGATE_WINDOWS_SUPERVISED="1",
        FRIGATE_FFMPEG_ROOT=str(RUNTIME / "ffmpeg"),
        FRIGATE_CPU_MODEL_PATH=str(RUNTIME / "models" / "cpu_model.tflite"),
        FRIGATE_CPU_AUDIO_MODEL_PATH=str(RUNTIME / "models" / "cpu_audio_model.tflite"),
        FRIGATE_WEB_DIR=str(WEB),
        DEFAULT_FFMPEG_VERSION="8.0",
        INCLUDED_FFMPEG_VERSIONS="8.0",
        LIBAVFORMAT_VERSION_MAJOR="62",
        OPENVINO_TELEMETRY_OPTOUT="1",
        PYTHONPATH=str(ROOT),
        PYTHONUTF8="1",
    )
    os.environ.setdefault("HF_HOME", str(data / "config" / "model_cache" / "huggingface"))

    # Frigate's path constants are initialized from the environment on import.
    from ruamel.yaml import YAML

    from frigate.config.network import NetworkingConfig
    from frigate.util.config import find_config_file

    go2rtc = RUNTIME / "go2rtc" / "go2rtc.exe"
    for path in (
        go2rtc,
        RUNTIME / "ffmpeg" / "bin" / "ffmpeg.exe",
        RUNTIME / "ffmpeg" / "bin" / "ffprobe.exe",
        RUNTIME / "models" / "cpu_model.tflite",
        WEB / "index.html",
    ):
        if not path.is_file():
            raise RuntimeError(f"Run Install-Frigate.ps1 to provide {path.name}")

    cache = data / "cache"
    for path in (data / "config", cache):
        path.mkdir(parents=True, exist_ok=True)
    restart_file = cache / ".restart_requested"
    go2rtc_config = cache / "go2rtc.yaml"
    os.environ["FRIGATE_GO2RTC_CONFIG_PATH"] = str(go2rtc_config)

    while not stop_file.exists():
        restart_file.unlink(missing_ok=True)
        config_file = Path(find_config_file())
        config = {}
        if config_file.is_file():
            with config_file.open(encoding="utf-8") as file:
                config = YAML(typ="safe").load(file) or {}
        ports = NetworkingConfig.model_validate(config.get("networking", {})).listen
        check_ports(ports.internal_port, ports.external_port)
        # Publish only the browser-facing port for the local desktop window.
        pending = data / ".desktop-port.tmp"
        pending.write_text(str(ports.external_port), encoding="ascii")
        pending.replace(data / ".desktop-port")

        services = {}
        commands = {
            "go2rtc": [str(go2rtc), f"-config={go2rtc_config}"],
            "frigate": [sys.executable, "-u", "-m", "frigate"],
            "nginx": [
                sys.executable,
                "-u",
                "-m",
                "frigate.windows_gateway",
                "--port",
                str(ports.external_port),
                "--internal-port",
                str(ports.internal_port),
            ],
        }
        try:
            subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "docker/main/rootfs/usr/local/go2rtc/create_config.py"),
                ],
                cwd=ROOT,
                check=True,
            )
            for name, command in commands.items():
                log = data / "logs" / name / "current"
                log.parent.mkdir(parents=True, exist_ok=True)
                with log.open("wb") as output:
                    services[name] = subprocess.Popen(
                        command,
                        cwd=ROOT,
                        stdout=output,
                        stderr=subprocess.STDOUT,
                        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
                    )

            print(f"Frigate is starting at http://127.0.0.1:{ports.external_port}")
            print(f"Startup log and initial admin password: {data / 'logs/frigate/current'}")
            wait_for_backend(services, stop_file, data)
            while not restart_file.exists() and not stop_file.exists():
                check_services(services, data)
                time.sleep(0.25)
        finally:
            stop_services(services)
            # The generated configuration can contain camera credentials.
            go2rtc_config.unlink(missing_ok=True)

    return 0


def main() -> int:
    """Handle start and stop commands for a local native instance."""
    if os.name != "nt":
        raise SystemExit("This launcher requires Windows")

    import msvcrt

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=WINDOWS_DIR / "data")
    parser.add_argument("--stop", action="store_true")
    parser.add_argument("--desktop", action="store_true")
    args = parser.parse_args()
    data = args.data_dir.resolve()
    stop_file = data / ".stop_requested"
    if args.stop:
        stop_file.touch()
        return 0

    data.mkdir(parents=True, exist_ok=True)
    with (data / ".instance.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise SystemExit(f"Frigate already holds the instance lock in {data}") from None

        stop_file.unlink(missing_ok=True)
        if args.desktop:
            os.environ.pop("PYTHONHOME", None)
            os.environ["PYTHONNOUSERSITE"] = "1"
            logs = data / "logs"
            logs.mkdir(exist_ok=True)
            sys.stdout = sys.stderr = (logs / "desktop.log").open(
                "w", encoding="utf-8", buffering=1
            )
        try:
            return run_services(data, stop_file)
        except KeyboardInterrupt:
            return 0
        except (RuntimeError, OSError, subprocess.CalledProcessError) as error:
            raise SystemExit(str(error)) from None
        finally:
            stop_file.unlink(missing_ok=True)
            (data / ".desktop-port").unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main())

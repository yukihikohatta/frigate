"""Copy the installed native dependencies into a standalone Frigate app folder."""

import argparse
import os
import shutil
import subprocess
from pathlib import Path

WINDOWS = Path(__file__).resolve().parent
ROOT = WINDOWS.parent
RUNTIME = WINDOWS / ".runtime"
DEFAULT_APP = WINDOWS / "dist" / "Frigate" / "app"


def copy_tree(source: Path, target: Path, *exclude: str) -> None:
    """Copy runtime files while excluding bytecode tied to the build machine."""
    shutil.copytree(
        source,
        target,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", *exclude),
        dirs_exist_ok=True,
    )


def stage(app: Path) -> None:
    """Bundle only application assets and dependencies, leaving user data in place."""
    runtime = app / "windows" / ".runtime"
    python = runtime / "python"
    for relative in (
        "LICENSE",
        "labelmap.txt",
        "audio-labelmap.txt",
        "windows/run_frigate.py",
        "docker/main/rootfs/usr/local/go2rtc/create_config.py",
    ):
        destination = app / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / relative, destination)

    copy_tree(ROOT / "frigate", app / "frigate", "test")
    copy_tree(ROOT / "migrations", app / "migrations")
    copy_tree(ROOT / "web/dist", app / "web/dist")
    for name in ("ffmpeg", "go2rtc", "models"):
        copy_tree(RUNTIME / name, runtime / name)

    # The development venv contains absolute paths to its original interpreter.
    # Install its packages directly beside the bundled standard library instead.
    copy_tree(RUNTIME / "python", python, "site-packages", "Scripts")
    packages = Path("Lib/site-packages")
    # Native extension headers are build inputs. TensorFlow ships nested C++
    # headers whose names also exceed the default Windows path length limit.
    copy_tree(RUNTIME / "venv" / packages, python / packages, "include")

    for required in (
        app / "web/dist/index.html",
        runtime / "ffmpeg/bin/ffmpeg.exe",
        runtime / "ffmpeg/bin/ffprobe.exe",
        runtime / "go2rtc/go2rtc.exe",
        runtime / "models/cpu_model.tflite",
        runtime / "models/cpu_audio_model.tflite",
    ):
        if not required.is_file():
            raise FileNotFoundError(required)

    # Ignore the developer's Python settings and per-user packages during verification.
    subprocess.run(
        [
            str(python / "python.exe"),
            "-E",
            "-s",
            "-B",
            "-c",
            "import aiohttp, cv2, fastapi, ai_edge_litert.interpreter, "
            "frigate.app, frigate.windows_gateway",
        ],
        cwd=app,
        env={**os.environ, "OPENVINO_TELEMETRY_OPTOUT": "1"},
        check=True,
    )


def main() -> None:
    """Stage an application directory after running Install-Frigate.ps1."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", type=Path, default=DEFAULT_APP)
    args = parser.parse_args()
    stage(args.app.resolve())
    print(f"Verified standalone runtime in {args.app}")


if __name__ == "__main__":
    main()

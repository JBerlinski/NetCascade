"""Install (or update) the NetCascade plugin into the QGIS user profile.

Usage::

    uv run python scripts/install_plugin.py            # copy + vendor NetworkX
    uv run python scripts/install_plugin.py --link     # symlink instead of copy (development)
    uv run python scripts/install_plugin.py --profile myprofile

What it does
------------
1. Finds the QGIS plugin folder of the given profile (default ``default``):
   Windows ``%APPDATA%/QGIS/QGIS3/profiles/<profile>/python/plugins``,
   Linux ``~/.local/share/QGIS/QGIS3/profiles/<profile>/python/plugins``,
   macOS ``~/Library/Application Support/QGIS/QGIS3/profiles/<profile>/python/plugins``.
2. Copies ``netcascade/`` there (removing a previous copy).
3. Downloads a pure-Python copy of NetworkX into ``netcascade/vendor/`` with
   ``uv pip install --target`` (QGIS does not ship NetworkX).

Afterwards start QGIS, open *Wtyczki → Zarządzaj wtyczkami → Zainstalowane*
and enable **NetCascade**.
"""

from __future__ import annotations

import argparse
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "netcascade"


def plugin_dir(profile: str) -> Path:
    """Return the plugins folder of a QGIS profile for this OS."""
    system = platform.system()
    if system == "Windows":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    elif system == "Darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path.home() / ".local" / "share"
    return base / "QGIS" / "QGIS3" / "profiles" / profile / "python" / "plugins"


def vendor_networkx(target: Path) -> None:
    """Place NetworkX (pure Python) into ``target`` so the QGIS Python can import it."""
    target.mkdir(parents=True, exist_ok=True)
    cmd = ["uv", "pip", "install", "--target", str(target), "--no-deps", "networkx>=3.2"]
    try:
        subprocess.run(cmd, check=True)
    except (FileNotFoundError, subprocess.CalledProcessError):
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--target",
                str(target),
                "--no-deps",
                "networkx>=3.2",
            ],
            check=True,
        )


def main() -> int:
    """Copy or link the plugin and vendor its dependency."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--profile", default="default")
    ap.add_argument(
        "--link", action="store_true", help="symlink the repository folder (development)"
    )
    ap.add_argument("--no-vendor", action="store_true", help="skip downloading NetworkX")
    args = ap.parse_args()

    dest_root = plugin_dir(args.profile)
    dest_root.mkdir(parents=True, exist_ok=True)
    dest = dest_root / "netcascade"
    if dest.is_symlink() or dest.exists():
        if dest.is_symlink():
            dest.unlink()
        else:
            shutil.rmtree(dest)
    if args.link:
        dest.symlink_to(SRC, target_is_directory=True)
        print(f"dowiązanie: {dest} -> {SRC}")
        vendor_target = SRC / "vendor"
    else:
        shutil.copytree(SRC, dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        print(f"skopiowano wtyczkę do {dest}")
        vendor_target = dest / "vendor"
    if not args.no_vendor:
        vendor_networkx(vendor_target)
        print(f"NetworkX w {vendor_target}")
    print("Uruchom QGIS: Wtyczki → Zarządzaj wtyczkami → Zainstalowane → włącz NetCascade.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Validate the Windows build inputs, or the two executables in a finished folder."""
import argparse
import importlib
import json
import marshal
import os
import platform
import struct
import sys
import sysconfig
import tempfile
import tomllib
import types
from importlib import metadata
from pathlib import Path

from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[1]
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
MODULES = PROJECT["tool"]["setuptools"]["py-modules"]
SEED = Path("packaging/custom_crystals_local.json")


def check_seed(path):
    if json.loads(path.read_text(encoding="utf-8")) != {"structures": []}:
        raise ValueError(f"Public crystal seed must contain exactly an empty structures list: {path}")


def preflight():
    if sys.platform != "win32" or sys.version_info[:2] != (3, 12) or sysconfig.get_platform() != "win-amd64":
        raise RuntimeError(f"Expected Windows x86-64 Python 3.12, got {sys.executable} {sys.version} {platform.machine()}")
    print(f"Windows build interpreter: {sys.executable} ({platform.python_version()})", flush=True)
    for filename in ("assets/CrysDiS.ico", "assets/CrysDiS.png", "packaging/windows.spec.in",
                     "packaging/README-Windows.txt", "packaging/CrysDiS.exe.config", "tests/smoke_abtem_bundle.py"):
        (ROOT / filename).resolve(strict=True)
    check_seed(ROOT / SEED)
    # PyInstaller otherwise silently drops tkinter when Tcl cannot open
    # init.tcl, leaving recovery and file pickers unavailable in the release.
    import tkinter
    from PyInstaller.utils.hooks.tcl_tk import tcltk_info
    print(f"Tcl {tkinter.Tcl().eval('info patchlevel')}", flush=True)
    if not tcltk_info.available or not tcltk_info.data_files:
        raise RuntimeError("PyInstaller cannot discover the Tcl/Tk libraries used by native dialogs.")
    build_requirements = (ROOT / "requirements-build.txt").read_text(encoding="utf-8").splitlines()
    declarations = PROJECT["project"]
    for item in (*declarations["dependencies"], *declarations["optional-dependencies"]["package"], *build_requirements):
        if not item.strip() or item.lstrip().startswith("#"):
            continue
        requirement = Requirement(item)
        if requirement.marker and not requirement.marker.evaluate():
            continue
        installed = metadata.version(requirement.name)
        if not requirement.specifier.contains(installed, prereleases=True):
            raise RuntimeError(f"{requirement} required, found {installed}")
    sys.path.insert(0, str(ROOT))
    with tempfile.TemporaryDirectory(prefix="crysdis-build-check-") as scratch:
        os.environ.update(LOCALAPPDATA=scratch, WIN_PD_OVERRIDE_LOCAL_APPDATA=scratch,
                          USERPROFILE=scratch, APPDATA=scratch, MPLCONFIGDIR=scratch,
                          CRYSDIS_DESKTOP="0", NUMBA_CACHE_DIR=scratch)
        for name in MODULES:
            path = ROOT / (name + ".py")
            compile(path.read_bytes(), str(path), "exec")
            module = importlib.import_module(name)
            if Path(module.__file__).resolve() != path:
                raise RuntimeError(f"{name} imported from {module.__file__}, expected {path}")
        for name in ("abtem", "ase", "dask", "numba", "pyfftw", "threadpoolctl", "PyInstaller", "webview"):
            importlib.import_module(name)
    print(f"Validated {len(MODULES)} application modules and Windows build requirements.", flush=True)


def normalized_code(code):
    # PyInstaller rewrites embedded filenames; retain bytecode, constants, flags,
    # locations and exception handling information when checking for stale source.
    constants = tuple(normalized_code(item) if isinstance(item, types.CodeType) else item
                      for item in code.co_consts)
    return code.replace(co_filename="<source>", co_consts=constants)


def verify_executable(path, subsystem):
    from PyInstaller.archive.readers import CArchiveReader

    with path.open("rb") as stream:
        stream.seek(0x3C)
        pe_offset = struct.unpack("<I", stream.read(4))[0]
        stream.seek(pe_offset)
        if stream.read(6) != b"PE\x00\x00\x64\x86":
            raise ValueError(f"{path}: expected an x86-64 Windows executable")
        stream.seek(pe_offset + 24 + 68)
        if struct.unpack("<H", stream.read(2))[0] != subsystem:
            raise ValueError(f"{path}: incorrect PE subsystem (expected {subsystem})")
    archive = CArchiveReader(str(path))
    pyz = archive.open_embedded_archive("PYZ.pyz")
    if "pyi_rth__tkinter" not in archive.toc:
        raise RuntimeError(f"{path}: missing Tcl/Tk runtime initialization hook")
    for name in ("tkinter", "tkinter.messagebox", "tkinter.filedialog"):
        if name not in pyz.toc:
            raise RuntimeError(f"{path}: missing native dialog dependency {name}")
    for name in MODULES:
        filename = name + ".py"
        frozen = marshal.loads(archive.extract(name)) if name == "CrysDiS" else pyz.extract(name)
        source = compile((ROOT / filename).read_bytes(), filename, "exec", optimize=0)
        if not isinstance(frozen, types.CodeType) or normalized_code(frozen) != normalized_code(source):
            raise RuntimeError(f"{path}: missing or stale frozen code for {name}")
    print(f"{path.name}: PE subsystem and all {len(MODULES)} frozen modules match.", flush=True)


def verify_bundle(bundle):
    internal = bundle / "_internal"
    verify_executable(bundle / "CrysDiS.exe", 2)
    verify_executable(bundle / "CrysDiS_batch.exe", 3)
    check_seed(internal / SEED.name)
    for asset in (ROOT / "assets").rglob("*"):
        if asset.is_file() and asset.read_bytes() != (internal / asset.relative_to(ROOT)).read_bytes():
            raise ValueError(f"Packaged asset differs: {asset.name}")
    for filename in ("README-Windows.txt", "CrysDiS.exe.config"):
        if (bundle / filename).read_bytes() != (ROOT / "packaging" / filename).read_bytes():
            raise ValueError(f"Packaged {filename} differs from the build input")
    for filename in ("_tkinter.pyd", "_tcl_data/init.tcl", "_tk_data/tk.tcl",
                     "pythonnet/runtime/Python.Runtime.dll", "clr_loader/ffi/dlls/amd64/ClrLoader.dll",
                     "webview/lib/Microsoft.Web.WebView2.Core.dll", "webview/lib/Microsoft.Web.WebView2.WinForms.dll",
                     "webview/lib/runtimes/win-x64/native/WebView2Loader.dll", "abtem/parametrizations/data/lobato.json",
                     "abtem/parametrizations/data/kirkland.json"):
        if not (internal / filename).is_file():
            raise FileNotFoundError(internal / filename)
    versions = {dist.metadata["Name"].lower(): dist.version for dist in metadata.distributions(path=[str(internal)])}
    for name in ("abtem", "ase", "numpy", "scipy"):
        if versions.get(name) != metadata.version(name):
            raise ValueError(f"Missing or stale {name} distribution metadata in {internal}")
    print("Verified release seed, assets, README, native libraries, potential tables and scientific metadata.", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("preflight")
    commands.add_parser("bundle").add_argument("folder", type=Path)
    args = parser.parse_args()
    if args.action == "preflight":
        preflight()
    else:
        verify_bundle(args.folder.resolve(strict=True))

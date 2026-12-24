"""Archive a verified Windows onedir build and write its SHA-256 sidecar."""
from hashlib import file_digest
from pathlib import Path
from tempfile import TemporaryDirectory
import tomllib
from zipfile import ZIP_DEFLATED, ZipFile


def main():
    root = Path(__file__).resolve().parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    dist = root / "dist"
    bundle = dist / "CrysDiS"
    archive = dist / f"CrysDiS-Windows-v{project['project']['version']}.zip"
    checksum = archive.with_suffix(".zip.sha256")
    if archive.exists() or checksum.exists():
        raise FileExistsError(f"Preserve or move the existing {archive.name} and its checksum before rebuilding.")
    for required in ("CrysDiS.exe", "CrysDiS_batch.exe", "README-Windows.txt", "_internal/custom_crystals_local.json"):
        (bundle / required).resolve(strict=True)
    if (bundle / "CrysDiS.exe.config").read_bytes() != (root / "packaging/CrysDiS.exe.config").read_bytes():
        raise ValueError("Rebuild the Windows GUI with the current .NET configuration before archiving.")
    with TemporaryDirectory(dir=dist) as scratch:
        staged = Path(scratch) / archive.name
        with ZipFile(staged, "w", ZIP_DEFLATED, compresslevel=6, strict_timestamps=False) as output:
            for path in sorted(bundle.rglob("*")):
                if path.is_file():
                    output.write(path, path.relative_to(dist).as_posix())
        with staged.open("rb") as stream:
            digest = file_digest(stream, "sha256").hexdigest()
        sidecar = staged.with_suffix(".zip.sha256")
        sidecar.write_text(f"{digest}  {archive.name}\n", encoding="ascii")
        staged.rename(archive)
        sidecar.rename(checksum)
    print(f"{archive} ({archive.stat().st_size:,} bytes)\nSHA-256 {digest}", flush=True)


if __name__ == "__main__":
    main()

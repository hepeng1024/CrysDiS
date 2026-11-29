$ErrorActionPreference = "Stop"

Set-Location $PSScriptRoot

$Python = if ($env:PYTHON) { $env:PYTHON } else { "python" }
& $Python -c 'import abtem, ase, dask, threadpoolctl, PyInstaller, webview'
if ($LASTEXITCODE -ne 0) {
    throw 'Build dependencies are missing or broken. Run: python -m pip install -e ".[package]"'
}
$PythonPrefix = & $Python -c "import sys; print(sys.prefix)"
$CondaLibraryBin = Join-Path $PythonPrefix "Library\bin"

$PyInstallerArgs = @(
    "--noconfirm",
    "--clean",
    "--onedir",
    "--windowed",
    "--name", "CrysDiS",
    "--icon", "assets\CrysDiS.ico",
    "--add-data", "assets;assets",
    "--add-data", "custom_crystals_local.json;.",
    "--hidden-import", "webview",
    "--collect-all", "nicegui",
    "--collect-data", "pymatgen",
    "--collect-data", "periodictable",
    "--collect-all", "abtem",
    "--collect-data", "ase",
    "--collect-data", "dask",
    "--copy-metadata", "abtem",
    "--copy-metadata", "ase",
    "--copy-metadata", "numpy",
    "--hidden-import", "scipy._external.array_api_compat.numpy.fft"
)

if (Test-Path $CondaLibraryBin) {
    $PyInstallerArgs += @(
        "--paths", $CondaLibraryBin,
        "--add-binary", "$CondaLibraryBin\*.dll;."
    )
}

$PyInstallerArgs += "CrysDiS.py"

& $Python -m PyInstaller @PyInstallerArgs
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller build failed.' }

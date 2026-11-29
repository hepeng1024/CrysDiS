$ErrorActionPreference = "Stop"

Set-Location $PSScriptRoot

$Python = if ($env:PYTHON) { $env:PYTHON } else { "python" }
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
    "--collect-data", "periodictable"
)

$HasAbtem = & $Python -c 'import importlib.util; print(int(importlib.util.find_spec("abtem") is not None))'
if ($HasAbtem -eq "1") {
    $PyInstallerArgs += @(
        "--collect-all", "abtem", "--collect-data", "ase", "--collect-data", "dask",
        "--copy-metadata", "abtem", "--copy-metadata", "ase", "--copy-metadata", "numpy"
    )
}

if (Test-Path $CondaLibraryBin) {
    $PyInstallerArgs += @(
        "--paths", $CondaLibraryBin,
        "--add-binary", "$CondaLibraryBin\*.dll;."
    )
}

$PyInstallerArgs += "CrysDiS.py"

& $Python -m PyInstaller @PyInstallerArgs

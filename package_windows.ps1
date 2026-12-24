param(
    [switch] $VerifyOnly,
    [string] $Bundle = (Join-Path $PSScriptRoot 'dist\CrysDiS')
)
$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    $Python = if ($env:PYTHON) { $env:PYTHON } else { 'python' }
    $Verifier = 'packaging\windows_verify.py'
    if (-not $VerifyOnly) {
        if ($PSBoundParameters.ContainsKey('Bundle')) { throw '-Bundle is only valid with -VerifyOnly.' }
        & $Python -m pip check
        if ($LASTEXITCODE -ne 0) { throw 'Python dependency consistency check failed.' }
        & $Python $Verifier preflight
        if ($LASTEXITCODE -ne 0) { throw 'Windows release preflight failed.' }

        # Regenerate the local spec from the portable recipe for each build.
        $SpecDir = New-Item -ItemType Directory -Force -Path 'build\windows-recipe'
        $Spec = Join-Path $SpecDir.FullName 'CrysDiS.spec'
        Copy-Item -LiteralPath 'packaging\windows.spec.in' -Destination $Spec
        & $Python -m PyInstaller --clean --noconfirm --distpath dist --workpath build $Spec
        if ($LASTEXITCODE -ne 0) { throw 'PyInstaller build failed.' }
        # The .NET Framework reads the host config beside the executable.
        Copy-Item -LiteralPath 'packaging\README-Windows.txt', 'packaging\CrysDiS.exe.config' -Destination $Bundle
    }
    & $Python $Verifier bundle $Bundle
    if ($LASTEXITCODE -ne 0) { throw 'Frozen Windows bundle check failed.' }
    & $Python 'tests\smoke_abtem_bundle.py' (Join-Path $Bundle 'CrysDiS.exe')
    if ($LASTEXITCODE -ne 0) { throw 'Frozen abTEM calculation failed.' }
    Write-Output "Build verified: $Bundle"
} finally {
    Pop-Location
}

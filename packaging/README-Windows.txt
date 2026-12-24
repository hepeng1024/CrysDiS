CrysDiS v0.3.0 for Windows x64

Extract the whole ZIP into a folder you can write to. Open the CrysDiS folder
and double-click CrysDiS.exe. Keep CrysDiS.exe.config beside CrysDiS.exe,
together with CrysDiS_batch.exe and the _internal folder. The package includes
Python, abTEM and the scientific libraries.

Use the complete package from a trusted release. The GUI's .NET configuration
allows managed libraries marked as downloaded to load with full trust in the
GUI process. This includes the bundled Python.NET and WebView2 libraries.

The native window uses Windows .NET Framework and the Microsoft Edge WebView2
Evergreen Runtime. If WebView2 is missing, Microsoft's installer is available at
https://developer.microsoft.com/microsoft-edge/webview2/#download-section

To run exported SAED jobs, open PowerShell in the extracted CrysDiS folder.
For command help and a queue example, run

    .\CrysDiS_batch.exe --help
    .\CrysDiS_batch.exe .\jobs --workers 1 --memory-mb 4096 --output .\results --resume

Open a completed .saed.zip from the Dynamic workspace using Open.

If the native window fails to appear

If a library fails to load, check that CrysDiS.exe.config is present beside
CrysDiS.exe. Extract the full release into a new local folder and try again.

Wait for the startup prompt. Choose Yes to open a new session in your default
browser or No to end the failed attempt. To request browser mode directly,
open a fresh PowerShell in the extracted folder and run

    $env:CRYSDIS_NATIVE = '0'
    $session = Start-Process .\CrysDiS.exe -PassThru

Keep that terminal open. Finish any running calculations and close the browser
tab. To stop this session's local server, run

    if (-not $session.HasExited) { $session.Kill() }

Close that PowerShell to clear its browser-mode setting.

For a native startup report, use a fresh PowerShell in the extracted folder
and run

    $env:CRYSDIS_DIAGNOSTICS = '1'
    .\CrysDiS.exe

Record the time, what appeared, and the Windows and WebView2 versions. The main
process and its workers write separate startup-*.log and stacks-*.log files in
%LOCALAPPDATA%\CrysDiS\logs. Include the files from that attempt when reporting
the problem. Your crystal library and saved settings are separate from these logs.

param([string]$InnoCompiler = '', [string]$NodeExecutable = '', [switch]$SkipFrontend)
$ErrorActionPreference = 'Stop'
$taskOther = Split-Path -Parent $PSScriptRoot
$taskRoot = Split-Path -Parent $taskOther
$taskFrontend = Join-Path $taskRoot '前端功能'
$taskBackend = Join-Path $taskRoot '后端功能'
$taskWeb = Join-Path $taskFrontend 'web'
$taskPython = Join-Path $taskOther '.venv\Scripts\python.exe'
$taskDist = Join-Path $taskOther '运行文件\v0512'
$taskBuild = Join-Path $taskOther '构建缓存\v0512'
$taskEvidence = Join-Path $taskOther 'verification'
$taskRuff = Join-Path $taskOther '.venv\Scripts\ruff.exe'
if (-not (Test-Path -LiteralPath $taskPython)) { throw 'Create 其它/.venv and install 其它/requirements-build.txt first.' }
if (-not (Test-Path -LiteralPath $taskRuff)) { throw 'The pinned Ruff executable is missing; install requirements.txt.' }
Set-Location -LiteralPath $taskRoot
$env:PYTHONPATH = $taskFrontend + ';' + $taskBackend
$env:PYTHONIOENCODING = 'utf-8'
$env:QT_QPA_PLATFORM = 'offscreen'
if (-not $NodeExecutable) { $NodeExecutable = (Get-Command node.exe -ErrorAction Stop).Source }
# Tests are release gates even when the caller intentionally reuses Vue dist.
& $taskPython -m unittest discover -s (Join-Path $taskOther 'tests') -v 2>&1 | Tee-Object -FilePath (Join-Path $taskEvidence 'v0512-release-python-tests.txt')
if ($LASTEXITCODE -ne 0) { throw 'Python release tests failed; packaging stopped.' }
Push-Location -LiteralPath $taskWeb
try {
    $taskTests = @(Get-ChildItem -LiteralPath (Join-Path $taskWeb 'tests') -Filter '*.test.js' -File | ForEach-Object FullName)
    if ($taskTests.Count -eq 0) { throw 'No frontend unit tests found.' }
    & $NodeExecutable --test @taskTests 2>&1 | Tee-Object -FilePath (Join-Path $taskEvidence 'v0512-release-frontend-tests.txt')
    if ($LASTEXITCODE -ne 0) { throw 'Frontend release tests failed; packaging stopped.' }
} finally { Pop-Location }
if (-not $SkipFrontend) {
    $taskVite = Join-Path $taskWeb 'node_modules\vite\bin\vite.js'
    if (-not (Test-Path -LiteralPath $taskVite)) { throw 'Run npm ci in 前端功能/web before building.' }
    Push-Location -LiteralPath $taskWeb
    try {
        & $NodeExecutable $taskVite build
        if ($LASTEXITCODE -ne 0) { throw 'Vue production build failed.' }
    } finally { Pop-Location }
}
if (-not (Test-Path -LiteralPath (Join-Path $taskWeb 'dist\index.html'))) { throw 'Vue dist/index.html is missing.' }
& $taskPython -m pip freeze | Set-Content -LiteralPath (Join-Path $taskOther 'requirements-v0512-lock.txt') -Encoding utf8
if ($LASTEXITCODE -ne 0) { throw 'Could not record exact build dependencies.' }
$taskBasePython = & $taskPython -c 'import sys; print(sys.base_prefix)'
if ($LASTEXITCODE -ne 0) { throw 'Cannot locate the Python base runtime.' }
# Avoid document-runtime ICU DLLs with incompatible exports being accidentally bundled.
$env:PATH = (Join-Path $taskOther '.venv\Scripts') + ';' + $taskBasePython + ';' + (Join-Path $env:SystemRoot 'System32') + ';' + $env:SystemRoot
& $taskPython (Join-Path $PSScriptRoot 'collect_workbench_licenses.py')
if ($LASTEXITCODE -ne 0) { throw 'Workbench license collection failed.' }
& $taskPython -m PyInstaller --noupx --clean --noconfirm --windowed --name ReviewDeskReading --paths $taskBackend --distpath $taskDist --workpath $taskBuild --specpath (Join-Path $taskOther 'packaging\v0512') --icon (Join-Path $taskFrontend 'resources\reviewdesk.ico') --add-binary ($taskRuff+';tools') --add-data ($taskWeb+'\dist;web') --add-data ($taskOther+'\licenses-workbench;licenses') --add-data ($taskOther+'\LICENSE;.') --add-data ($taskOther+'\WORKBENCH_THIRD_PARTY_NOTICES.md;.') --exclude-module PySide6 --exclude-module shiboken6 --exclude-module tkinter --exclude-module pytest --exclude-module httpx --exclude-module httpcore --exclude-module uvicorn.loops.uvloop --exclude-module uvicorn.protocols.http.httptools_impl --exclude-module uvicorn.protocols.websockets (Join-Path $taskFrontend 'workbench.py')
if ($LASTEXITCODE -ne 0) { throw 'Workbench PyInstaller build failed.' }
$taskBundle = Join-Path $taskDist 'ReviewDeskReading'
Copy-Item -LiteralPath (Join-Path $taskOther 'README.md'),(Join-Path $taskOther 'WORKBENCH_THIRD_PARTY_NOTICES.md'),(Join-Path $taskOther 'LICENSE') -Destination $taskBundle -Force
& $taskPython (Join-Path $PSScriptRoot 'archive_workbench.py') --check-secrets
if ($LASTEXITCODE -ne 0) { throw 'Credential preflight rejected the installer inputs.' }
& $taskPython (Join-Path $PSScriptRoot 'inspect_workbench_bundle.py')
if ($LASTEXITCODE -ne 0) { throw 'Frozen source, frontend, Ruff or license verification failed.' }
$taskSmokeDirectory = Join-Path $taskEvidence ('v0512-build-smoke-' + [Guid]::NewGuid().ToString('N').Substring(0,10))
$null = New-Item -ItemType Directory -Path $taskSmokeDirectory
$taskSmoke = Join-Path $taskSmokeDirectory 'result.json'
$taskSmokeData = Join-Path $taskSmokeDirectory 'userdata'
$taskSavedPath = $env:PATH
$taskSavedPythonPath = $env:PYTHONPATH
$taskSavedPythonHome = $env:PYTHONHOME
try {
    $env:PATH = (Join-Path $env:SystemRoot 'System32') + ';' + $env:SystemRoot
    $env:PYTHONPATH = 'C:\ReviewDesk-No-Python'
    $env:PYTHONHOME = $null
    $taskProcess = Start-Process -FilePath (Join-Path $taskBundle 'ReviewDeskReading.exe') -WindowStyle Hidden -ArgumentList @('--no-browser','--data-dir',('"'+$taskSmokeData+'"'),'--smoke-test',('"'+$taskSmoke+'"')) -PassThru
    if (-not $taskProcess.WaitForExit(180000)) { $taskProcess.Kill(); $taskProcess.WaitForExit(); throw 'Frozen release smoke timed out.' }
    $taskProcess.WaitForExit()
    if ($taskProcess.ExitCode -ne 0 -or -not (Test-Path -LiteralPath $taskSmoke)) { throw 'Frozen release smoke failed.' }
    $taskResult = Get-Content -LiteralPath $taskSmoke -Raw -Encoding UTF8 | ConvertFrom-Json
    if (-not $taskResult.ok -or -not $taskResult.frozen -or -not $taskResult.auto_exported -or -not $taskResult.download_verified -or -not $taskResult.review_saved -or -not $taskResult.ruff_verified -or -not $taskResult.quality_dimensions -or -not $taskResult.specification_snapshot -or -not $taskResult.external_evidence -or -not $taskResult.verification_record -or -not $taskResult.idempotent_submission -or -not $taskResult.review_journal -or $taskResult.source_executed -or -not $taskResult.frontend_served -or $taskResult.api_called -or $taskResult.version -ne '0.5.12') { throw 'Frozen release smoke assertions failed.' }
} finally {
    $env:PATH = $taskSavedPath
    $env:PYTHONPATH = $taskSavedPythonPath
    $env:PYTHONHOME = $taskSavedPythonHome
}
if (-not $InnoCompiler) { $InnoCompiler = Join-Path $taskOther '.tools\InnoSetup\ISCC.exe' }
if (-not (Test-Path -LiteralPath $InnoCompiler)) { throw 'Inno Setup compiler missing; pass -InnoCompiler.' }
& $InnoCompiler (Join-Path $taskOther 'packaging\reviewdesk-workbench.iss')
if ($LASTEXITCODE -ne 0) { throw 'Workbench installer compilation failed.' }
Get-FileHash -LiteralPath (Join-Path $taskOther '安装包\ReviewDeskReading-0.5.12-Setup-win-x64.exe') -Algorithm SHA256 | Format-List

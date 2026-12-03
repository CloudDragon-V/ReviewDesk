param(
    [string]$InnoCompiler = '',
    [string]$NodeExecutable = '',
    [string]$BackendTestLog = '',
    [string]$FrontendTestLog = '',
    [switch]$SkipFrontend
)
$ErrorActionPreference = 'Stop'
$taskOther = Split-Path -Parent $PSScriptRoot
$taskRoot = Split-Path -Parent $taskOther
$taskFrontend = Join-Path $taskRoot '前端功能'
$taskBackend = Join-Path $taskRoot '后端功能'
$taskWeb = Join-Path $taskFrontend 'web'
$taskPython = Join-Path $taskOther '.venv\Scripts\python.exe'
$taskRuff = Join-Path $taskOther '.venv\Scripts\ruff.exe'
$taskMetadataJson = & $taskPython (Join-Path $PSScriptRoot 'release_metadata.py')
if ($LASTEXITCODE -ne 0) { throw 'Release metadata validation failed.' }
$taskMetadata = $taskMetadataJson | ConvertFrom-Json
$taskTag = $taskMetadata.tag
$taskDist = Join-Path $taskOther ('运行文件\' + $taskMetadata.directory)
$taskBuild = Join-Path $taskOther ('构建缓存\' + $taskTag)
$taskEvidence = Join-Path $taskOther 'verification'
$taskRelease = Join-Path $taskOther '安装包'
$taskPrefix = $taskMetadata.prefix
if ((Test-Path -LiteralPath $taskRelease) -and @(Get-ChildItem -LiteralPath $taskRelease -Filter ($taskPrefix + '-*') -File | Where-Object { $_.Extension -in @('.exe','.zip') }).Count) { throw 'This version already has release artifacts. Increment the version instead of overwriting history.' }
$taskOtherAbsolute = [IO.Path]::GetFullPath($taskOther).TrimEnd('\')
foreach ($taskOutputRoot in @($taskDist, $taskBuild, (Join-Path $taskOther ('packaging\' + $taskTag)))) {
    $taskOutputAbsolute = [IO.Path]::GetFullPath($taskOutputRoot)
    if (-not $taskOutputAbsolute.StartsWith($taskOtherAbsolute + '\', [StringComparison]::OrdinalIgnoreCase)) {
        throw 'Build output must remain inside the intended project workspace.'
    }
    $taskExistingParent = $taskOutputAbsolute
    while ($taskExistingParent) {
        if (Test-Path -LiteralPath $taskExistingParent) {
            if ((Get-Item -LiteralPath $taskExistingParent -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw 'Build output must not pass through a filesystem link or junction.'
            }
        }
        $taskExistingParent = Split-Path -Parent $taskExistingParent
    }
}
New-Item -ItemType Directory -Path $taskEvidence -Force | Out-Null
# No-argument builds must test current sources, never trust a previous release's green log.
if (-not $BackendTestLog) {
    $BackendTestLog = Join-Path $taskEvidence ($taskTag + '-current-python-tests.txt')
    $taskTestPythonPath = $env:PYTHONPATH
    $taskTestEncoding = $env:PYTHONIOENCODING
    try {
        $env:PYTHONPATH = $taskBackend + ';' + $taskFrontend
        $env:PYTHONIOENCODING = 'utf-8'
        & $taskPython -m unittest discover -s (Join-Path $taskOther 'tests') -v 2>&1 | Tee-Object -FilePath $BackendTestLog
        if ($LASTEXITCODE -ne 0) { throw 'Current backend release tests failed.' }
    } finally { $env:PYTHONPATH = $taskTestPythonPath; $env:PYTHONIOENCODING = $taskTestEncoding }
}
if (-not $FrontendTestLog) {
    $FrontendTestLog = Join-Path $taskEvidence ($taskTag + '-current-frontend-tests.txt')
    if (-not $NodeExecutable) { $NodeExecutable = (Get-Command node.exe -ErrorAction Stop).Source }
    Push-Location -LiteralPath $taskWeb
    try {
        $taskFrontendTests = @(Get-ChildItem -LiteralPath (Join-Path $taskWeb 'tests') -Filter '*.test.js' -File | ForEach-Object { $_.FullName })
        if (-not $taskFrontendTests.Count) { throw 'No frontend test files were found.' }
        & $NodeExecutable --test --test-reporter=tap @taskFrontendTests 2>&1 | Tee-Object -FilePath $FrontendTestLog
        if ($LASTEXITCODE -ne 0) { throw 'Current frontend release tests failed.' }
    } finally { Pop-Location }
}

# Reuse the final test evidence supplied by the caller; do not rerun the full suites.
foreach ($taskRequired in @($taskPython, $taskRuff, $BackendTestLog, $FrontendTestLog)) {
    if (-not (Test-Path -LiteralPath $taskRequired -PathType Leaf)) { throw ('Required build input is missing: ' + $taskRequired) }
}
$taskBackendResult = Get-Content -LiteralPath $BackendTestLog -Raw -Encoding UTF8
if ($taskBackendResult -notmatch '(?m)^Ran \d+ tests? in ' -or $taskBackendResult -notmatch '(?m)^OK(?: \(skipped=\d+\))?\s*$' -or $taskBackendResult -match '(?m)^FAILED\b') {
    throw 'The supplied backend test log is not a successful unittest run.'
}
$taskFrontendResult = Get-Content -LiteralPath $FrontendTestLog -Raw -Encoding UTF8
if ($taskFrontendResult -notmatch '(?m)^(?:#|ℹ)\s+fail 0\s*$' -or $taskFrontendResult -notmatch '(?m)^(?:#|ℹ)\s+pass [1-9]\d*\s*$' -or $taskFrontendResult -match '(?m)^not ok\b') {
    throw 'The supplied frontend test log is not a successful Node test run.'
}
New-Item -ItemType Directory -Path $taskDist, $taskBuild, $taskEvidence, $taskRelease -Force | Out-Null
Copy-Item -LiteralPath $BackendTestLog -Destination (Join-Path $taskEvidence ($taskTag + '-release-python-tests.txt')) -Force
Copy-Item -LiteralPath $FrontendTestLog -Destination (Join-Path $taskEvidence ($taskTag + '-release-frontend-tests.txt')) -Force
$taskStage = Join-Path $taskBuild ('release-' + [Guid]::NewGuid().ToString('N').Substring(0, 10))
$taskStageDist = Join-Path $taskStage 'dist'
$taskSavedLocation = Get-Location
$taskSavedPath = $env:PATH
$taskSavedPythonPath = $env:PYTHONPATH
$taskSavedPythonHome = $env:PYTHONHOME
$taskSavedEncoding = $env:PYTHONIOENCODING
try {
    Set-Location -LiteralPath $taskRoot
    $env:PYTHONPATH = $taskFrontend + ';' + $taskBackend
    $env:PYTHONIOENCODING = 'utf-8'
    $taskVersion = & $taskPython -c 'from reviewdesk.workbench import APP_VERSION; print(APP_VERSION)'
    if ($LASTEXITCODE -ne 0 -or $taskVersion.Trim() -ne $taskMetadata.version) { throw 'Backend version changed during release preparation.' }
    if (-not $SkipFrontend) {
        if (-not $NodeExecutable) { $NodeExecutable = (Get-Command node.exe -ErrorAction Stop).Source }
        $taskVite = Join-Path $taskWeb 'node_modules\vite\bin\vite.js'
        if (-not (Test-Path -LiteralPath $taskVite)) { throw 'Install the locked frontend dependencies before building.' }
        Push-Location -LiteralPath $taskWeb
        try {
            & $NodeExecutable $taskVite build
            if ($LASTEXITCODE -ne 0) { throw 'Vue production build failed.' }
        } finally { Pop-Location }
    }
    if (-not (Test-Path -LiteralPath (Join-Path $taskWeb 'dist\index.html'))) { throw 'Vue dist/index.html is missing.' }
    & $taskPython -m pip freeze | Set-Content -LiteralPath (Join-Path $taskOther $taskMetadata.lock_file) -Encoding UTF8
    if ($LASTEXITCODE -ne 0) { throw 'Could not record build dependencies.' }
    $taskBasePython = & $taskPython -c 'import sys; print(sys.base_prefix)'
    if ($LASTEXITCODE -ne 0) { throw 'Cannot locate the bundled Python base runtime.' }
    $taskRuntime = Join-Path $taskStage 'python-runtime'
    & $taskPython (Join-Path $PSScriptRoot 'prepare_standalone_python.py') --source ($taskBasePython.Trim()) --output $taskRuntime --verify-report (Join-Path $taskEvidence ($taskTag + '-runtime-build.json'))
    if ($LASTEXITCODE -ne 0) { throw 'Independent standard-library Python preparation or verification failed.' }
    # Keep unrelated document-runtime ICU DLLs out of PyInstaller's dependency search.
    $env:PATH = (Join-Path $taskOther '.venv\Scripts') + ';' + $taskBasePython.Trim() + ';' + (Join-Path $env:SystemRoot 'System32') + ';' + $env:SystemRoot
    $env:PYTHONHOME = $null
    $taskNotices = Join-Path $taskOther 'WORKBENCH_THIRD_PARTY_NOTICES.md'
    & $taskPython (Join-Path $PSScriptRoot 'collect_workbench_licenses.py')
    if ($LASTEXITCODE -ne 0) { throw 'Runtime license collection failed.' }
    $taskNoticeText = (Get-Content -LiteralPath $taskNotices -Raw -Encoding UTF8) -replace 'ReviewDesk Reading 0\.5\.13', ('ReviewDesk Reading ' + $taskMetadata.version)
    [IO.File]::WriteAllText($taskNotices, $taskNoticeText, [Text.UTF8Encoding]::new($false))
    & $taskPython -m PyInstaller --noupx --clean --noconfirm --windowed --name ReviewDeskReading --paths $taskBackend --distpath $taskStageDist --workpath (Join-Path $taskStage 'pyinstaller') --specpath (Join-Path $taskOther ('packaging\' + $taskTag)) --icon (Join-Path $taskFrontend 'resources\reviewdesk.ico') --add-binary ($taskRuff+';tools') --add-data ($taskWeb+'\dist;web') --add-data ($taskRuntime+';python-runtime') --add-data ($taskOther+'\licenses-workbench;licenses') --add-data ($taskOther+'\LICENSE;.') --add-data ($taskNotices+';.') --exclude-module PySide6 --exclude-module shiboken6 --exclude-module tkinter --exclude-module pytest --exclude-module uvicorn.loops.uvloop --exclude-module uvicorn.protocols.http.httptools_impl --exclude-module uvicorn.protocols.websockets (Join-Path $taskFrontend 'workbench.py')
    if ($LASTEXITCODE -ne 0) { throw 'Workbench PyInstaller build failed.' }
    $taskBundle = Join-Path $taskStageDist 'ReviewDeskReading'
    Copy-Item -LiteralPath (Join-Path $taskOther 'README.md'), $taskNotices, (Join-Path $taskOther 'LICENSE') -Destination $taskBundle -Force
    $taskGuideDirectory = Join-Path $taskBundle '需求规则目录'
    New-Item -ItemType Directory -Path $taskGuideDirectory -Force | Out-Null
    Get-ChildItem -LiteralPath (Join-Path $taskOther '需求规则目录') -Filter '*.md' -File | ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $taskGuideDirectory -Force }

    $taskSmokeDirectory = Join-Path $taskEvidence (($taskTag + '-build-smoke-') + [Guid]::NewGuid().ToString('N').Substring(0, 10))
    New-Item -ItemType Directory -Path $taskSmokeDirectory | Out-Null
    $taskSmoke = Join-Path $taskSmokeDirectory 'result.json'
    $taskSmokeData = Join-Path $taskSmokeDirectory 'userdata'
    $taskBuildPath = $env:PATH
    $taskBuildPythonPath = $env:PYTHONPATH
    try {
        $env:PATH = (Join-Path $env:SystemRoot 'System32') + ';' + $env:SystemRoot
        $env:PYTHONPATH = 'C:\ReviewDesk-No-Python'
        $env:PYTHONHOME = $null
        $taskProcess = Start-Process -FilePath (Join-Path $taskBundle 'ReviewDeskReading.exe') -WindowStyle Hidden -ArgumentList @('--no-browser', '--data-dir', ('"'+$taskSmokeData+'"'), '--smoke-test', ('"'+$taskSmoke+'"')) -PassThru
        $taskDeadline = [DateTime]::UtcNow.AddSeconds(180)
        while (-not $taskProcess.WaitForExit(1000)) {
            if ([DateTime]::UtcNow -gt $taskDeadline) { $taskProcess.Kill(); throw 'Frozen preview smoke timed out.' }
        }
        $taskProcess.WaitForExit()
        if ($taskProcess.ExitCode -ne 0 -or -not (Test-Path -LiteralPath $taskSmoke)) { throw 'Frozen preview smoke failed.' }
        $taskSmokeResult = Get-Content -LiteralPath $taskSmoke -Raw -Encoding UTF8 | ConvertFrom-Json
        foreach ($taskCheck in @('ok','frozen','frontend_served','auto_exported','download_verified','review_saved','ruff_verified','quality_dimensions','specification_snapshot','external_evidence','verification_record','idempotent_submission','review_journal')) {
            if (-not $taskSmokeResult.$taskCheck) { throw ('Frozen preview smoke assertion failed: ' + $taskCheck) }
        }
        if ($taskSmokeResult.api_called -or $taskSmokeResult.source_executed -or $taskSmokeResult.version -ne $taskMetadata.version -or $taskSmokeResult.build_id -ne $taskMetadata.build_id) { throw 'Frozen preview smoke version or execution boundary failed.' }
    } finally {
        $env:PATH = $taskBuildPath
        $env:PYTHONPATH = $taskBuildPythonPath
    }
    & $taskPython (Join-Path $PSScriptRoot 'prepare_standalone_python.py') --output (Join-Path $taskBundle '_internal\python-runtime') --verify-only --verify-report (Join-Path $taskEvidence ($taskTag + '-runtime-verification.json'))
    if ($LASTEXITCODE -ne 0) { throw 'Bundled standard-library Python fixture failed.' }
    & $taskPython (Join-Path $PSScriptRoot 'archive_workbench.py') --bundle $taskBundle --check-secrets
    if ($LASTEXITCODE -ne 0) { throw 'Source/bundle credential preflight failed.' }
    & $taskPython (Join-Path $PSScriptRoot 'inspect_workbench_bundle.py') --bundle $taskBundle
    if ($LASTEXITCODE -ne 0) { throw 'Bundle source, resources or runtime validation failed.' }
    & $taskPython (Join-Path $PSScriptRoot 'publish_workbench_bundle.py') --bundle $taskBundle
    if ($LASTEXITCODE -ne 0) { throw 'Flat publication stopped; existing running applications were left untouched.' }
    if (-not $InnoCompiler) { $InnoCompiler = Join-Path $taskOther '.tools\InnoSetup\ISCC.exe' }
    if (-not (Test-Path -LiteralPath $InnoCompiler)) { throw 'Inno Setup compiler missing; pass -InnoCompiler.' }
    & $InnoCompiler ('/DMyAppVersion=' + $taskMetadata.version) ('/DBundleDir=' + $taskDist) (Join-Path $taskOther 'packaging\reviewdesk-workbench.iss')
    if ($LASTEXITCODE -ne 0) { throw 'Workbench installer compilation failed.' }
    Get-FileHash -LiteralPath (Join-Path $taskRelease ($taskPrefix + '-Setup-win-x64.exe')) -Algorithm SHA256 | Format-List
} finally {
    $env:PATH = $taskSavedPath
    $env:PYTHONPATH = $taskSavedPythonPath
    $env:PYTHONHOME = $taskSavedPythonHome
    $env:PYTHONIOENCODING = $taskSavedEncoding
    Set-Location -LiteralPath $taskSavedLocation.Path
}

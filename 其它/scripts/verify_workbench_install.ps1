param([switch]$KeepInstalled, [string]$InnoCompiler)
$ErrorActionPreference = 'Stop'
$taskOther = Split-Path -Parent $PSScriptRoot
$taskEvidence = Join-Path $taskOther 'verification'
$taskInstall = Join-Path $taskEvidence 'v0512-installed-app'
$taskData = Join-Path $taskEvidence 'v0512-installed-userdata'
$taskInstaller = Join-Path $taskOther '安装包\ReviewDeskReading-0.5.12-Setup-win-x64.exe'
$taskReleaseInstaller = $taskInstaller
$taskEvidenceResolved = [IO.Path]::GetFullPath($taskEvidence)
$taskInstallResolved = [IO.Path]::GetFullPath($taskInstall)
if (-not $taskInstallResolved.StartsWith($taskEvidenceResolved + '\', [StringComparison]::OrdinalIgnoreCase)) { throw 'Unsafe isolated install directory.' }
if (-not (Test-Path -LiteralPath $taskInstaller)) { throw 'Build the v0.5.12 installer first.' }
$taskReleaseHash = (Get-FileHash -LiteralPath $taskReleaseInstaller -Algorithm SHA256).Hash.ToLowerInvariant()
$taskNewRegistry = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{A3C99F8B-48EE-4C35-8C32-5F773401F8E7}_is1'
$taskVerificationRegistry = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{29B78AD1-518F-46DA-99B4-BA77057115EE}_is1'
$taskVerificationMode = 'release_installer'
$taskNormalSnapshot = $null
$taskNormalExe = $null
$taskNormalExeHash = $null
$taskNormalProcesses = @()
function Get-TaskRegistrySnapshot([string]$RegistryPath) {
    if (-not (Test-Path -LiteralPath $RegistryPath)) { return $null }
    $taskRegistryKey = Get-Item -LiteralPath $RegistryPath
    $taskValues = [ordered]@{}
    foreach ($taskValueName in ($taskRegistryKey.GetValueNames() | Sort-Object)) {
        $taskValues[$taskValueName] = @{kind=$taskRegistryKey.GetValueKind($taskValueName).ToString();value=$taskRegistryKey.GetValue($taskValueName)}
    }
    return ConvertTo-Json -InputObject $taskValues -Depth 5 -Compress
}
if (Test-Path -LiteralPath $taskNewRegistry) {
    $taskExistingInstall = (Get-ItemProperty -LiteralPath $taskNewRegistry).InstallLocation
    if ($taskExistingInstall -and [IO.Path]::GetFullPath($taskExistingInstall).TrimEnd('\') -ne $taskInstallResolved.TrimEnd('\')) {
        $taskVerificationMode = 'isolated_app_id'
        $taskNormalSnapshot = Get-TaskRegistrySnapshot $taskNewRegistry
        $taskNormalExe = Join-Path $taskExistingInstall 'ReviewDeskReading.exe'
        if (-not (Test-Path -LiteralPath $taskNormalExe)) { throw 'Registered normal application is missing; cannot verify its preservation.' }
        $taskNormalExeHash = (Get-FileHash -LiteralPath $taskNormalExe -Algorithm SHA256).Hash.ToLowerInvariant()
        $taskNormalProcesses = @(Get-CimInstance Win32_Process -Filter "Name='ReviewDeskReading.exe'" | Where-Object {
            $_.ExecutablePath -and [IO.Path]::GetFullPath($_.ExecutablePath) -eq [IO.Path]::GetFullPath($taskNormalExe)
        } | ForEach-Object { @{pid=$_.ProcessId;created=$_.CreationDate} })
        if (Test-Path -LiteralPath $taskVerificationRegistry) {
            $taskPriorVerificationPath = (Get-ItemProperty -LiteralPath $taskVerificationRegistry).InstallLocation
            if (-not $taskPriorVerificationPath -or [IO.Path]::GetFullPath($taskPriorVerificationPath).TrimEnd('\') -ne $taskInstallResolved.TrimEnd('\')) {
                throw 'Verification AppId is registered outside the isolated directory.'
            }
        }
        if (-not $InnoCompiler) { $InnoCompiler = Join-Path $taskOther '.tools\InnoSetup\ISCC.exe' }
        if (-not (Test-Path -LiteralPath $InnoCompiler)) { throw 'Inno Setup compiler missing; pass -InnoCompiler.' }
        $taskVerificationName = 'ReviewDeskReading-0.5.12-Verification-Setup'
        & $InnoCompiler '/DVerificationBuild' (('/O' + $taskEvidence)) (('/F' + $taskVerificationName)) (Join-Path $taskOther 'packaging\reviewdesk-workbench.iss')
        if ($LASTEXITCODE -ne 0) { throw 'Isolated verification installer compilation failed.' }
        $taskInstaller = Join-Path $taskEvidence ($taskVerificationName + '.exe')
    }
}
$taskLegacy = Join-Path $env:LOCALAPPDATA 'Programs\ReviewDesk\ReviewDesk.exe'
$taskLegacyHash = if (Test-Path -LiteralPath $taskLegacy) { (Get-FileHash -LiteralPath $taskLegacy -Algorithm SHA256).Hash } else { $null }
function Invoke-TaskProcess([string]$Executable, [string[]]$TaskArguments, [int]$TimeoutSeconds = 180) {
    $taskProcess = Start-Process -FilePath $Executable -WindowStyle Hidden -ArgumentList $TaskArguments -WorkingDirectory $taskEvidence -PassThru
    if (-not $taskProcess.WaitForExit($TimeoutSeconds * 1000)) {
        $taskProcess.Kill()
        $taskProcess.WaitForExit()
        throw ('Verification process timed out: ' + $Executable)
    }
    $taskProcess.WaitForExit()
    if ($taskProcess.ExitCode -ne 0) { throw ('Verification process failed: ' + $taskProcess.ExitCode + ' ' + $Executable) }
    return $taskProcess.ExitCode
}
$taskLog = Join-Path $taskEvidence 'v0512-installer.log'
$taskInstallExit = Invoke-TaskProcess $taskInstaller @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART','/CURRENTUSER','/NOICONS',('/DIR="'+$taskInstall+'"'),('/LOG="'+$taskLog+'"'))
$taskInstalledRegistry = if ($taskVerificationMode -eq 'isolated_app_id') { $taskVerificationRegistry } else { $taskNewRegistry }
$taskRegisteredInstall = (Get-ItemProperty -LiteralPath $taskInstalledRegistry).InstallLocation
if ([IO.Path]::GetFullPath($taskRegisteredInstall).TrimEnd('\') -ne $taskInstallResolved.TrimEnd('\')) { throw 'Verification installer used an unexpected directory.' }
$env:PATH = (Join-Path $env:SystemRoot 'System32') + ';' + $env:SystemRoot
$env:PYTHONPATH = 'C:\ReviewDesk-No-Python'
$env:PYTHONHOME = $null
$taskSmoke = Join-Path $taskEvidence 'v0512-installed-smoke.json'
$taskApp = Join-Path $taskInstall 'ReviewDeskReading.exe'
$taskInstalledExeHash = (Get-FileHash -LiteralPath $taskApp -Algorithm SHA256).Hash.ToLowerInvariant()
$taskApplicationExit = Invoke-TaskProcess $taskApp @('--no-browser','--data-dir',('"'+$taskData+'"'),'--smoke-test',('"'+$taskSmoke+'"'))
$taskResult = Get-Content -LiteralPath $taskSmoke -Raw -Encoding UTF8 | ConvertFrom-Json
if (-not $taskResult.ok -or -not $taskResult.frozen -or -not $taskResult.auto_exported -or -not $taskResult.download_verified -or -not $taskResult.frontend_served -or -not $taskResult.review_saved -or -not $taskResult.ruff_verified -or -not $taskResult.quality_dimensions -or -not $taskResult.specification_snapshot -or -not $taskResult.external_evidence -or -not $taskResult.verification_record -or -not $taskResult.idempotent_submission -or -not $taskResult.review_journal -or $taskResult.source_executed -or $taskResult.version -ne '0.5.12' -or $taskResult.api_called) { throw 'Frozen app smoke validation failed.' }
$taskUninstallExit = $null
if (-not $KeepInstalled) {
    $taskUninstallExit = Invoke-TaskProcess (Join-Path $taskInstall 'unins000.exe') @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART')
    if (Test-Path -LiteralPath $taskApp) { throw 'Uninstaller left the executable behind.' }
}
$taskLegacyPreserved = if ($taskLegacyHash) { (Test-Path -LiteralPath $taskLegacy) -and (Get-FileHash -LiteralPath $taskLegacy -Algorithm SHA256).Hash -eq $taskLegacyHash } else { -not (Test-Path -LiteralPath $taskLegacy) }
if (-not $taskLegacyPreserved) { throw 'Legacy v0.1 executable changed during v0.5.12 verification.' }
$taskNormalRegistryPreserved = $true
$taskNormalApplicationPreserved = $true
$taskNormalProcessesPreserved = $true
if ($taskVerificationMode -eq 'isolated_app_id') {
    $taskNormalRegistryPreserved = (Get-TaskRegistrySnapshot $taskNewRegistry) -eq $taskNormalSnapshot
    $taskNormalApplicationPreserved = (Test-Path -LiteralPath $taskExistingInstall) -and (Test-Path -LiteralPath $taskNormalExe) -and (Get-FileHash -LiteralPath $taskNormalExe -Algorithm SHA256).Hash.ToLowerInvariant() -eq $taskNormalExeHash
    foreach ($taskExistingProcess in $taskNormalProcesses) {
        $taskCurrentProcess = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $taskExistingProcess.pid)
        if (-not $taskCurrentProcess -or $taskCurrentProcess.CreationDate -ne $taskExistingProcess.created) { $taskNormalProcessesPreserved = $false }
    }
    if (-not $taskNormalRegistryPreserved -or -not $taskNormalApplicationPreserved -or -not $taskNormalProcessesPreserved) { throw 'Normal installation or running process changed during isolated verification.' }
}
$taskReleasePreserved = (Get-FileHash -LiteralPath $taskReleaseInstaller -Algorithm SHA256).Hash.ToLowerInvariant() -eq $taskReleaseHash
if (-not $taskReleasePreserved) { throw 'Release installer changed during verification.' }
$taskReport = @{installer_exit=$taskInstallExit;application_exit=$taskApplicationExit;uninstall_exit=$taskUninstallExit;application_removed=(-not (Test-Path -LiteralPath $taskApp));preserved_user_knowledge=(Test-Path -LiteralPath (Join-Path $taskData 'knowledge.db'));preserved_user_manuals=(Test-Path -LiteralPath (Join-Path $taskData 'manuals'));legacy_v01_preserved=$taskLegacyPreserved;isolated_path=$env:PATH;pythonpath=$env:PYTHONPATH;host_os=[System.Environment]::OSVersion.VersionString;other_physical_computer_tested=$false;api_called=$false;smoke=$taskResult}
$taskReport.verified_at = [DateTime]::UtcNow.ToString('o')
$taskReport.installer_sha256 = (Get-FileHash -LiteralPath $taskInstaller -Algorithm SHA256).Hash.ToLowerInvariant()
$taskReport.verification_mode = $taskVerificationMode
$taskReport.installer_path = $taskInstaller
$taskReport.release_installer_path = $taskReleaseInstaller
$taskReport.release_installer_sha256 = $taskReleaseHash
$taskReport.release_installer_unchanged = $taskReleasePreserved
$taskReport.normal_registry_preserved = $taskNormalRegistryPreserved
$taskReport.normal_application_preserved = $taskNormalApplicationPreserved
$taskReport.normal_processes_preserved = $taskNormalProcessesPreserved
$taskReport.normal_running_pids = @($taskNormalProcesses | ForEach-Object { $_.pid })
$taskReport.normal_executable_sha256 = $taskNormalExeHash
$taskReport.isolated_install_path = $taskInstallResolved
$taskReport.verification_registry = $taskInstalledRegistry
$taskReport.installed_executable_sha256 = $taskInstalledExeHash
$taskReport | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $taskEvidence 'v0512-installer-verification.json') -Encoding UTF8
$taskReport | ConvertTo-Json -Depth 6

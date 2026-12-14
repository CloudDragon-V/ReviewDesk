# Validate a fresh per-user install of the native app and uninstall only that copy.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$SetupPath,
    [Parameter(Mandatory)][string]$EvidenceDir
)
$ErrorActionPreference = 'Stop'
$desktopVersion = '0.9.10'
$desktopBuild = '20261214.18'
$desktopId = '{51FA2893-98DF-4C9F-A1F6-D045CE399B2C}_is1'
$registryRoot = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall'
$desktopKey = Join-Path $registryRoot $desktopId
$setup = Get-Item -LiteralPath $SetupPath
if ($setup.PSIsContainer -or $setup.Name -ne "ReviewDeskDesktop-$desktopVersion-Setup-win-x64.exe") {
    throw "Expected the ReviewDeskDesktop $desktopVersion Windows x64 installer."
}
# An old installer renamed to match this version could rewrite its original uninstall key.
$resource = $setup.VersionInfo
$fileVersion = @($resource.FileMajorPart, $resource.FileMinorPart, $resource.FileBuildPart, $resource.FilePrivatePart) -join '.'
if ($fileVersion -ne "$desktopVersion.0") {
    throw 'The installer version resource differs from the selected release. Nothing was started.'
}
$evidence = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($EvidenceDir)
$summary = Join-Path $evidence 'installer-verification.json'
$stage = Join-Path $evidence ('native-install-' + [Guid]::NewGuid().ToString('N').Substring(0, 12))
$install = Join-Path $stage 'app'
$program = Join-Path $install 'ReviewDeskDesktop.exe'
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$sourceImage = Join-Path $root '前端功能\resources\aurora.png'
$installedImage = Join-Path $install '_internal\resources\aurora.png'
$uninstall = Join-Path $install 'unins000.exe'
$data = Join-Path $stage 'userdata'
$smoke = Join-Path $stage 'installed-smoke.json'
$systemPath = (Join-Path $env:SystemRoot 'System32') + ';' + $env:SystemRoot
$netstat = Join-Path $env:SystemRoot 'System32\netstat.exe'

function Assert-DesktopPlainPath([string]$Target) {
    $ancestor = [IO.Path]::GetFullPath($Target)
    while ($ancestor) {
        if (Test-Path -LiteralPath $ancestor) {
            $item = Get-Item -LiteralPath $ancestor -Force
            if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw "Verification cannot traverse a link or junction: $ancestor"
            }
        }
        $ancestor = Split-Path -Parent $ancestor
    }
}

function Get-DesktopRegistration {
    foreach ($hive in 'HKCU:', 'HKLM:') {
        foreach ($parent in 'Software', 'Software\WOW6432Node') {
            $key = "$hive\$parent\Microsoft\Windows\CurrentVersion\Uninstall\$desktopId"
            if (Test-Path -LiteralPath $key) { $key }
        }
    }
}

function Assert-DesktopOwnership {
    $registration = Get-ItemProperty -LiteralPath $desktopKey
    $registered = $registration.InstallLocation
    if ($registration.DisplayVersion -ne $desktopVersion -or -not $registered -or
        [IO.Path]::GetFullPath($registered).TrimEnd('\') -ne $install -or
        $registration.UninstallString.Trim('"') -ne $uninstall) {
        throw 'Registration is not owned by this verification. Refusing to run or uninstall it.'
    }
    foreach ($path in $program, $uninstall) {
        Assert-DesktopPlainPath $path
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Incomplete installation: $path" }
    }
}

function Get-OtherApplicationState {
    # Only compare registrations and executable hashes. Never launch or stop a pre-existing copy.
    $state = [ordered]@{}
    foreach ($app in @(
        @{Name='ReviewDeskReading'; Id='{A3C99F8B-48EE-4C35-8C32-5F773401F8E7}_is1'},
        @{Name='ReviewDesk'; Id='{552E6870-092B-4C84-9C49-17046ED6E7DA}_is1'},
        @{Name='ReviewDeskDesktop'; Id='{D3299B1B-EC86-4ED1-B2C3-23FA34A296D2}_is1'},
        @{Name='ReviewDeskDesktop-0.9.1'; Id='{DE18A613-5132-4196-9A3E-C484C2E2436C}_is1'; Program='ReviewDeskDesktop.exe'},
        @{Name='ReviewDeskDesktop-0.9.2'; Id='{A4F5D64D-570C-435A-9C3F-77C04F80CA89}_is1'; Program='ReviewDeskDesktop.exe'},
        @{Name='ReviewDeskDesktop-0.9.3'; Id='{A9781260-6828-4546-970B-95FEAC30A28F}_is1'; Program='ReviewDeskDesktop.exe'},
        @{Name='ReviewDeskDesktop-0.9.4'; Id='{6DC99ED8-36D2-4BEC-A183-E3FB1C6E4B2B}_is1'; Program='ReviewDeskDesktop.exe'},
        @{Name='ReviewDeskDesktop-0.9.9'; Id='{DE5A23E3-7154-43EA-9887-91C35E735B26}_is1'; Program='ReviewDeskDesktop.exe'},
        @{Name="ReviewDeskDesktop-$desktopVersion"; Id=$desktopId; Program='ReviewDeskDesktop.exe'}
    )) {
        $name = $app.Name
        $key = Join-Path $registryRoot $app.Id
        $folder = Join-Path $env:LOCALAPPDATA "Programs\$name"
        if (Test-Path -LiteralPath $key) {
            $registration = Get-ItemProperty -LiteralPath $key
            $state[$name] = @($registration.InstallLocation, $registration.DisplayVersion, $registration.UninstallString)
            if ($registration.InstallLocation) { $folder = $registration.InstallLocation }
        }
        $binary = if ($app.Program) { $app.Program } else { "$name.exe" }
        $exe = Join-Path $folder $binary
        if (Test-Path -LiteralPath $exe -PathType Leaf) {
            $state["$name.exe"] = (Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash
        }
    }
    return ConvertTo-Json -InputObject $state -Compress
}

function Invoke-DesktopSetup([string]$Executable, [string[]]$Options) {
    $process = Start-Process -FilePath $Executable -WindowStyle Hidden -WorkingDirectory $stage -ArgumentList $Options -Wait -PassThru
    if ($process.ExitCode -ne 0) { throw "Inno Setup exit code $($process.ExitCode) for $Executable" }
    return $process.ExitCode
}

function Invoke-InstalledSmoke {
    if ((Test-Path -LiteralPath $data) -or (Test-Path -LiteralPath $smoke)) {
        throw 'Smoke test inputs are not fresh.'
    }
    $saved = @{}
    foreach ($name in 'PATH','PYTHONPATH','PYTHONHOME','QT_PLUGIN_PATH','QT_QPA_PLATFORM_PLUGIN_PATH','QT_QPA_PLATFORM','REVIEWDESK_DATA_DIR') {
        $saved[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
    }
    $process = $null
    try {
        foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $null, 'Process') }
        $env:PATH = $systemPath
        $env:QT_QPA_PLATFORM = 'windows'
        $options = @('--data-dir', ('"' + $data + '"'), '--smoke-test', ('"' + $smoke + '"'))
        $process = Start-Process -FilePath $program -WindowStyle Hidden -WorkingDirectory $stage -ArgumentList $options -PassThru
        $clock = [Diagnostics.Stopwatch]::StartNew()
        $samples = 0
        while (-not $process.HasExited) {
            # Both IP families. Discard unrelated sockets instead of logging a system network snapshot.
            $lines = & $netstat -ano
            if ($LASTEXITCODE -ne 0) { throw 'Could not sample Windows socket state.' }
            $owned = $lines | Where-Object { $_ -match ("\s+" + $process.Id + '\s*$') }
            if ($owned -match '^\s*TCP\s+\S+\s+\S+:0\s+' -or $owned -match '^\s*UDP\s+') {
                throw 'The installed desktop process opened a listening socket.'
            }
            if (-not $process.HasExited) { $samples++ }
            if ($clock.Elapsed.TotalSeconds -gt 180) { throw 'Installed application timed out.' }
            if ($process.WaitForExit(100)) { break }
        }
        $process.WaitForExit()
        if ($process.ExitCode -ne 0 -or $samples -lt 1) {
            throw "Installed smoke failed or ended before sampling. Exit $($process.ExitCode), samples $samples."
        }
        $result = Get-Content -LiteralPath $smoke -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($result.ok -isnot [bool] -or -not $result.ok -or $result.frozen -isnot [bool] -or
            -not $result.frozen -or $result.version -ne $desktopVersion -or $result.build -ne $desktopBuild -or
            $result.api_called -or
            $result.network_attempt -or @($result.web_modules).Count -ne 0) {
            throw 'The native smoke report did not confirm a successful offline frozen run.'
        }
        if (-not (Test-Path -LiteralPath $data -PathType Container)) { throw 'Missing isolated application data.' }
        return @{report=$result; exitCode=$process.ExitCode; samples=$samples; processId=$process.Id}
    } finally {
        foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name], 'Process') }
        if ($process -and -not $process.HasExited) {
            $process.Kill()
            $process.WaitForExit()
        }
    }
}

Assert-DesktopPlainPath $setup.FullName
Assert-DesktopPlainPath $stage
Assert-DesktopPlainPath $sourceImage
$expectedImageHash = (Get-FileHash -LiteralPath $sourceImage -Algorithm SHA256).Hash
if ((Test-Path -LiteralPath $summary) -or (Test-Path -LiteralPath $stage)) { throw 'Choose a fresh evidence directory.' }
if (Get-DesktopRegistration) { throw "ReviewDesk Desktop $desktopVersion is already registered. No installer was started." }
if (-not (Test-Path -LiteralPath $netstat -PathType Leaf)) { throw 'System netstat is required to check listeners.' }
$setupHash = (Get-FileHash -LiteralPath $setup.FullName -Algorithm SHA256).Hash
$before = Get-OtherApplicationState
[void][IO.Directory]::CreateDirectory($stage)
$quiet = @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART','/NOCLOSEAPPLICATIONS','/NORESTARTAPPLICATIONS')
$options = $quiet + @('/CURRENTUSER','/NOICONS','/TASKS=""',('/DIR="' + $install + '"'),('/LOG="' + $stage + '\install.log"'))
if ((Get-DesktopRegistration) -or (Test-Path -LiteralPath $install)) { throw 'Installation target no longer fresh.' }
$setupExit = Invoke-DesktopSetup $setup.FullName $options
Assert-DesktopOwnership
$undoHash = (Get-FileHash -LiteralPath $uninstall -Algorithm SHA256).Hash
try {
    $programHash = (Get-FileHash -LiteralPath $program -Algorithm SHA256).Hash
    if (Test-Path -LiteralPath (Join-Path $install '_internal\web')) { throw 'Unexpected web frontend.' }
    Assert-DesktopPlainPath $installedImage
    $installedImageHash = (Get-FileHash -LiteralPath $installedImage -Algorithm SHA256).Hash
    if ($installedImageHash -ne $expectedImageHash) { throw 'Installed aurora.png differs from the release source.' }
    $run = Invoke-InstalledSmoke
} finally {
    Assert-DesktopOwnership
    if ((Get-FileHash -LiteralPath $uninstall -Algorithm SHA256).Hash -ne $undoHash) {
        throw 'Verification uninstaller was replaced. Aborting.'
    }
    $undoExit = Invoke-DesktopSetup $uninstall ($quiet + @('/LOG="' + $stage + '\uninstall.log"'))
}
if ((Get-DesktopRegistration) -or (Test-Path -LiteralPath $program) -or
    (Test-Path -LiteralPath $uninstall) -or (Test-Path -LiteralPath $installedImage)) {
    throw 'Verification uninstaller left a registration, executable or desktop background behind.'
}
if ((Get-OtherApplicationState) -ne $before) { throw 'A pre-existing application changed during verification.' }
if ((Get-FileHash -LiteralPath $setup.FullName -Algorithm SHA256).Hash -ne $setupHash) { throw 'Setup changed during verification.' }
if (-not (Test-Path -LiteralPath $data -PathType Container)) { throw 'Uninstall removed external application data.' }
$report = [ordered]@{
    ok=$true; frozen=$run.report.frozen; verified_at=[DateTime]::UtcNow.ToString('o')
    version=$desktopVersion; build=$desktopBuild; registration=$desktopId; installer_file_version=$fileVersion
    aurora_sha256=$installedImageHash; aurora_matches_source=$true
    installer_sha256=$setupHash; installed_executable_sha256=$programHash
    installer_exit=$setupExit; application_exit=$run.exitCode; uninstall_exit=$undoExit
    installation=$install; user_data=$data; application_removed=$true; preserved_user_data=$true
    registration_removed=$true; existing_applications_preserved=$true; isolated_path=$systemPath
    process_id=$run.processId; listener_samples=$run.samples; listening_ports_detected=$false
    other_physical_computer_tested=$false; smoke=$run.report
}
$json = $report | ConvertTo-Json -Depth 12
Set-Content -LiteralPath $summary -Value $json -Encoding UTF8
$json

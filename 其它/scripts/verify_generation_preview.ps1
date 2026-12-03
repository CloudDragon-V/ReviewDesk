# Compatibility entry: installer verification uses the canonical isolated AppId workflow.
param([switch]$KeepInstalled, [string]$InnoCompiler)
$ErrorActionPreference = 'Stop'
& (Join-Path $PSScriptRoot 'verify_workbench_install.ps1') @PSBoundParameters

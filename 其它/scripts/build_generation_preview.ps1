# Compatibility entry: current releases follow the established Reading format.
param([string]$InnoCompiler = '', [string]$NodeExecutable = '', [string]$BackendTestLog = '', [string]$FrontendTestLog = '', [switch]$SkipFrontend)
$ErrorActionPreference = 'Stop'
& (Join-Path $PSScriptRoot 'build_workbench.ps1') @PSBoundParameters

#Requires -Version 5.1
<#
.SYNOPSIS
    Sample script exercising the PowerShell definition.
.PARAMETER Path
    Folder to scan.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Path,
    [int[]]$Ports = @(80, 443),
    [switch]$Force
)

# line comment with $notavariable
function Get-FolderReport {
    param([string]$Root, [int]$Depth = 2)
    $files = Get-ChildItem -Path $Root -Recurse -Depth $Depth | Where-Object { $_.Length -gt 1KB -and $_.Name -like '*.log' }
    foreach ($f in $files) {
        if ($f.Length -ge 0x400 -or $Force) { Write-Output "Big: $($f.FullName) ($([math]::Round($f.Length / 1MB, 2)) MB)" }
        elseif ($f.Name -notmatch '^tmp') { continue }
        else { break }
    }
    return $files.Count
}

$env:APP_MODE = 'prod'
$name = "World"; $n = 3.5e2; $ok = $true; $nothing = $null
Write-Host "Hello, $name! `$escaped `"quoted`" ""double"" path=$env:APP_MODE ${weird name}"
Write-Host 'single ''quoted'' with $no_interp'
$multi = "starts here
and continues here with $name
ends"

$here = @"
Dear $name,
total: $($files.Count + 1) files
"@

$raw = @'
literal $text with 'quotes' and "quotes"
'@

$table = @{ Key = 'value'; Num = 42 }
$list = @(1, 2, 3)
$list[0]..$list[2] | ForEach-Object { $_ * 2 } | Sort-Object -Descending
Invoke-Command -ComputerName $host -ScriptBlock { param($x) $x.ToUpper() } -ArgumentList $name
$t = [System.IO.Path]::Combine($Path, 'out')
try { Get-Item $t -ErrorAction Stop } catch { throw "failed: $_" } finally { Write-Verbose done }
switch -Regex ($name) { '^W' { 'starts with W' } default { 'other' } }
if (-not (Test-Path $t)) { New-Item -ItemType Directory -Path $t | Out-Null }
$s = $a -eq 1 -and $b -ne 2 -or $c -ceq 'X'
splat @args

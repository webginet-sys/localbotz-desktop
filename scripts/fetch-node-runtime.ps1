# Fetch the official Node.js Windows runtime for the Creator Hub
# sidecar and stage it at node-runtime\node.exe (shipped as a Tauri
# resource; src-tauri/src/main.rs prefers it over PATH). The zip is
# verified against nodejs.org SHASUMS256.txt before anything is used.
#   .\scripts\fetch-node-runtime.ps1
$ErrorActionPreference = "Stop"
$NodeVersion = "v20.18.1"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$Dest = Join-Path $Root "node-runtime"
$ZipName = "node-$NodeVersion-win-x64.zip"
$Base = "https://nodejs.org/dist/$NodeVersion"
$Tmp = Join-Path $env:TEMP "localbotz-node-runtime"
New-Item -ItemType Directory -Force -Path $Tmp, $Dest | Out-Null

Invoke-WebRequest "$Base/$ZipName" -OutFile (Join-Path $Tmp $ZipName)
Invoke-WebRequest "$Base/SHASUMS256.txt" -OutFile (Join-Path $Tmp "SHASUMS256.txt")
$Expected = (Select-String -Path (Join-Path $Tmp "SHASUMS256.txt") -Pattern $ZipName).Line.Split(" ")[0].Trim()
$Actual = (Get-FileHash (Join-Path $Tmp $ZipName) -Algorithm SHA256).Hash.ToLower()
if ($Actual -ne $Expected.ToLower()) {
  Write-Error "Node.js zip checksum mismatch: expected $Expected, got $Actual"
  exit 1
}
Expand-Archive (Join-Path $Tmp $ZipName) -DestinationPath $Tmp -Force
Copy-Item (Join-Path $Tmp "node-$NodeVersion-win-x64\node.exe") (Join-Path $Dest "node.exe") -Force
& (Join-Path $Dest "node.exe") --version
Write-Host "staged: $(Join-Path $Dest 'node.exe')"

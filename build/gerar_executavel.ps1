$ErrorActionPreference = "Stop"

Write-Host "=== 1. Limpando pastas dist e build anteriores ===" -ForegroundColor Cyan
Set-Location "$PSScriptRoot\.."
if (Test-Path "dist") { Remove-Item -Recurse -Force "dist" }
if (Test-Path "build\AgenteProtocolo") { Remove-Item -Recurse -Force "build\AgenteProtocolo" }

Write-Host "=== 2. Gerando AgenteProtocolo.exe via PyInstaller ===" -ForegroundColor Cyan
pyinstaller --noconfirm "build\AgenteProtocolo.spec"

Write-Host "=== 3. Gerando Instalador Windows (Inno Setup) ===" -ForegroundColor Cyan
$innoPaths = @(
    "${env:ProgramFiles}\Inno Setup 7\ISCC.exe",
    "${env:ProgramFiles(x86)}\Inno Setup 7\ISCC.exe",
    "${env:LOCALAPPDATA}\Programs\Inno Setup 7\ISCC.exe",
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "${env:ProgramFiles}\Inno Setup 6\ISCC.exe",
    "${env:LOCALAPPDATA}\Programs\Inno Setup 6\ISCC.exe"
)
$iscc = $innoPaths | Where-Object { Test-Path $_ } | Select-Object -First 1

if ($iscc) {
    & $iscc "build\instalador.iss"
    Write-Host "`nCONCLUÍDO! Instalador pronto para distribuição em:" -ForegroundColor Green
    Write-Host "dist\installer\Instalador_AgenteProtocolo.exe" -ForegroundColor Yellow
} else {
    Write-Warning "Executável gerado em dist\AgenteProtocolo\AgenteProtocolo.exe, mas o ISCC.exe do Inno Setup não foi encontrado."
}
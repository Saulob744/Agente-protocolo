param(
    [string]$PythonExe = ""
)

$ErrorActionPreference = "Stop"
$Raiz = Split-Path -Parent $PSScriptRoot
Set-Location $Raiz

if (-not $PythonExe) {
    if (Test-Path "$Raiz\.venv\Scripts\python.exe") {
        $PythonExe = "$Raiz\.venv\Scripts\python.exe"
    } else {
        $PythonExe = "python"
    }
}

Write-Host "=== Gerando executavel AgenteProtocolo.exe ===" -ForegroundColor Cyan

# Verifica se PyInstaller esta disponivel no ambiente informado
& $PythonExe -m PyInstaller --version | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Host "PyInstaller nao encontrado neste Python. Instale com:" -ForegroundColor Yellow
    Write-Host "  pip install pyinstaller" -ForegroundColor White
    exit 1
}

# Gera o pacote limpo em dist\AgenteProtocolo\AgenteProtocolo.exe
& $PythonExe -m PyInstaller --noconfirm --clean "build\AgenteProtocolo.spec"

Write-Host ""
Write-Host "Concluido! Pacote pronto para distribuicao em:" -ForegroundColor Green
Write-Host "  $Raiz\dist\AgenteProtocolo\AgenteProtocolo.exe" -ForegroundColor White
Write-Host ""
Write-Host "Para enviar a um colega, compacte a pasta 'dist\AgenteProtocolo' em .zip ou gere um instalador com Inno Setup." -ForegroundColor Gray

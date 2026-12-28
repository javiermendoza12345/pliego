# Prepares Pliego and creates its shortcuts. -SoloIconos skips the installation.
param([switch]$SoloIconos)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'

if (-not $SoloIconos) {
    if (-not (Test-Path $python)) {
        Write-Host 'Creando el entorno de Python...'
        if (Get-Command py -ErrorAction SilentlyContinue) { & py -3.13 -m venv (Join-Path $root '.venv') }
        elseif (Get-Command python -ErrorAction SilentlyContinue) { & python -m venv (Join-Path $root '.venv') }
        if (-not (Test-Path $python)) {
            throw 'Hace falta Python 3.13. Instálalo con: winget install Python.Python.3.13'
        }
    }
    Write-Host 'Instalando componentes. Puede tardar unos minutos...'
    & $python -m pip install --disable-pip-version-check -q -r (Join-Path $root 'requirements.txt')
    if ($LASTEXITCODE) { throw 'No se pudieron instalar los componentes. Revisa tu conexión.' }
}

$shell = New-Object -ComObject WScript.Shell
foreach ($place in 'Desktop', 'Programs') {
    $link = $shell.CreateShortcut((Join-Path ([Environment]::GetFolderPath($place)) 'Pliego.lnk'))
    $link.TargetPath = Join-Path $root '.venv\Scripts\pythonw.exe'
    $link.Arguments = 'app.py'
    $link.WorkingDirectory = $root
    $link.IconLocation = Join-Path $root 'static\icon.ico'
    $link.Description = 'Suite PDF local'
    $link.Save()
}
Write-Host 'Listo. Abre Pliego desde el escritorio o el menú Inicio.'

# Prepares Pliego and creates its shortcuts. -SoloIconos skips the installation; -SinIconos skips the shortcuts.
param([switch]$SoloIconos, [switch]$SinIconos)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'

if (-not $SoloIconos) {
    if (-not (Test-Path $python)) {
        Write-Host 'Creando el entorno de Python...'
        # The launcher may exist without version 3.13, so the plain command is tried next.
        foreach ($try in @('py', '-3.13'), @('python')) {
            if ((Test-Path $python) -or -not (Get-Command $try[0] -ErrorAction SilentlyContinue)) { continue }
            $rest = @($try | Select-Object -Skip 1)
            & $try[0] @rest -c 'import sys; sys.exit(sys.version_info[:2] != (3, 13))'
            if ($LASTEXITCODE -eq 0) { & $try[0] @rest -m venv (Join-Path $root '.venv') }
        }
        if (-not (Test-Path $python)) {
            throw 'Hace falta Python 3.13. Instálalo con: winget install Python.Python.3.13'
        }
    }
    Write-Host 'Instalando componentes. Puede tardar unos minutos...'
    & $python -m pip install --disable-pip-version-check -q -r (Join-Path $root 'requirements.txt')
    if ($LASTEXITCODE) { throw 'No se pudieron instalar los componentes. Revisa tu conexión.' }
}

if ($SinIconos) { Write-Host 'Listo.'; return }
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

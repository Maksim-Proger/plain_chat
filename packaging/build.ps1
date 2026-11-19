# Собирает инсталлятор: dist\PlainChat-Setup-<версия>.exe
# Запуск из корня проекта: powershell -ExecutionPolicy Bypass -File packaging\build.ps1
#
# Для последнего шага нужен Inno Setup (https://jrsoftware.org/isdl.php). Он нужен только
# для сборки инсталлятора: для работы готовой программы ничего из этого не требуется.

$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root

$python = Join-Path $root '.venv\Scripts\python.exe'
$tools = Join-Path $root '.tools'
$iscc = @(
    (Join-Path $tools 'inno\ISCC.exe'),
    (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup *\ISCC.exe'),
    (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup *\ISCC.exe'),
    (Join-Path $env:ProgramFiles 'Inno Setup *\ISCC.exe')
) | ForEach-Object { Get-Item $_ -ErrorAction SilentlyContinue } | Select-Object -First 1 -ExpandProperty FullName

function Invoke-Checked {
    param([string] $File, [string[]] $Arguments)
    & $File @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Команда завершилась с кодом ${LASTEXITCODE}: $File $Arguments" }
}

if (-not (Test-Path $python)) {
    Invoke-Checked 'python' @('-m', 'venv', '.venv')
    Invoke-Checked $python @('-m', 'pip', 'install', '--quiet', '-r', 'requirements-dev.txt')
}

Invoke-Checked $python @('-c', "from PIL import Image; Image.open('plainchat/assets/icon.png').save('packaging/icon.ico', sizes=[(16,16),(24,24),(32,32),(48,48),(64,64),(128,128),(256,256)])")

# Кэш PyInstaller тоже держим внутри проекта.
$env:PYINSTALLER_CONFIG_DIR = Join-Path $tools 'pyinstaller'
Invoke-Checked $python @('-m', 'PyInstaller', '--noconfirm', '--clean', '--log-level', 'WARN', '--distpath', 'dist', '--workpath', 'build', 'packaging\plainchat.spec')
Invoke-Checked $python @('packaging\check_bundle.py', 'dist\PlainChat')

if (-not $iscc) {
    Write-Output 'Программа собрана в dist\PlainChat. Для инсталлятора установите Inno Setup и запустите скрипт ещё раз.'
    exit 0
}
Invoke-Checked $iscc @('/Q', 'packaging\installer.iss')

Get-Item dist\PlainChat-Setup-*.exe | ForEach-Object { '{0}: {1:N0} МБ' -f $_.Name, ($_.Length / 1MB) }

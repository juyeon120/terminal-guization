# output\Jari.exe 를 만든다. Python 3.14 (Tk 9) 가 필요하다. PyInstaller 는 이 폴더의 .venv 에만 설치한다.
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
if (-not (Test-Path .venv)) { python -m venv .venv }
.\.venv\Scripts\python.exe -m pip install --quiet --disable-pip-version-check 'pyinstaller>=6.16'
if ($LASTEXITCODE) { exit $LASTEXITCODE }
.\.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --onefile --windowed --name Jari --icon ..\..\jari.ico `
    --distpath output --workpath .venv\build --specpath .venv\build jari_gui.py
if ($LASTEXITCODE) { exit $LASTEXITCODE }
Get-FileHash output\Jari.exe -Algorithm SHA256 | Format-List Hash, Path

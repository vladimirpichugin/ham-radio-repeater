param([string]$Python = ".\.venv\Scripts\python.exe")

$ErrorActionPreference = "Stop"
Push-Location $PSScriptRoot
try {
    $env:PYINSTALLER_CONFIG_DIR = Join-Path $PSScriptRoot "build\cache"
    New-Item -ItemType Directory -Force -Path build | Out-Null
    & $Python -c "from PySide6.QtWidgets import QApplication; from repeater.style import icon; app = QApplication(['build', '-platform', 'offscreen']); assert icon('radio', '#087762', 128).pixmap(128).save('build/radio.ico', 'ICO')"
    if ($LASTEXITCODE) { throw "Icon generation failed" }
    $icon = Join-Path $PSScriptRoot "build\radio.ico"
    $icons = Join-Path $PSScriptRoot "repeater\icons"
    & $Python -m PyInstaller --noconfirm --onefile --windowed --noupx --name DIYHamRadioRepeater `
        --icon $icon --specpath build --workpath build/work --distpath dist `
        --add-data "$icons;repeater/icons" main.py
    if ($LASTEXITCODE) { throw "PyInstaller failed" }
    $exe = Get-Item -LiteralPath dist/DIYHamRadioRepeater.exe
    $test = Start-Process -FilePath $exe.FullName -ArgumentList "--self-test" -WindowStyle Hidden -PassThru -Wait
    if ($test.ExitCode -ne 0) { throw "Packaged self-test failed ($($test.ExitCode))" }
    $exe | Select-Object FullName, Length
} finally {
    Pop-Location
}

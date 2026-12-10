param([string]$OutputDir = 'dist')

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
Push-Location -LiteralPath $repo
try {
    python -m PyInstaller --noconfirm --onefile --name OmniConvert `
        --icon (Join-Path $repo 'assets\omniconvert.ico') `
        --paths $repo --add-data "${repo}\frontend:frontend" `
        --collect-submodules omniconvert.engines --collect-data docutils `
        --collect-data docx --collect-submodules fontTools.ttLib.tables `
        --collect-submodules docutils.parsers.rst --hidden-import brotli `
        --exclude-module matplotlib --exclude-module IPython --exclude-module pytest `
        --exclude-module torch --exclude-module torchvision --exclude-module pandas `
        --exclude-module tensorflow --exclude-module jax --exclude-module sympy `
        --distpath $OutputDir --workpath 'build' --specpath 'build' `
        (Join-Path $PSScriptRoot 'windows_launcher.py')
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

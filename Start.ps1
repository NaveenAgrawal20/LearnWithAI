$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$venv = Join-Path $env:LOCALAPPDATA 'LearnWithAI\venv'
$python = Join-Path $venv 'Scripts\python.exe'
if (!(Test-Path -LiteralPath $python)) {
    uv venv $venv --python 3.13
    if ($LASTEXITCODE) { throw 'Could not create Python environment.' }
}
# The desktop app adds Codex to its own PATH, which a standalone shell may lack.
if (!(Get-Command codex.exe -ErrorAction SilentlyContinue) -and (Get-Command Get-AppxPackage -ErrorAction SilentlyContinue)) {
    $installation = (Get-AppxPackage -Name OpenAI.Codex -ErrorAction SilentlyContinue | Select-Object -First 1).InstallLocation
    if ($installation) {
        $resources = Join-Path $installation 'app\resources'
        if (Test-Path (Join-Path $resources 'codex.exe')) { $env:Path = "$resources;$env:Path" }
    }
}
& $python -c "import importlib.util, sys; sys.exit(any(importlib.util.find_spec(m) is None for m in ('fastapi','httpx','pymupdf','uvicorn','numpy','onnxruntime','tokenizers','bs4','markdown_it')))"
if ($LASTEXITCODE) {
    uv pip install --python $python -r requirements.txt
    if ($LASTEXITCODE) { throw 'Dependency installation failed.' }
}
& $python -m learnwithai @args

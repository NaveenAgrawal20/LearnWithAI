param([string]$Config)
$ErrorActionPreference = 'Stop'
$python = Join-Path $env:LOCALAPPDATA 'LearnWithAI\venv\Scripts\python.exe'
Set-Location -LiteralPath $PSScriptRoot
$cli = @('-m', 'learnwithai', '--print-data-dir')
if ($Config) { $cli += @('--config', $Config) }
if (Test-Path -LiteralPath $python) {
    $data = & $python @cli
} else {
    $cli = @('--print-data-dir')
    if ($Config) { $cli += @('--config', $Config) }
    $data = & learnwithai @cli
}
if ($LASTEXITCODE -ne 0 -or !$data) { throw 'Could not resolve the LearnWithAI data folder.' }
$models = @(
    @('encoder', 'Xenova/bge-small-en-v1.5', 'ea104dacec62c0de699686887e3f920caeb4f3e3'),
    @('reranker', 'Xenova/ms-marco-MiniLM-L-6-v2', 'a09144355adeed5f58c8ed011d209bf8ee5a1fec')
)
foreach ($model in $models) {
    $dir = Join-Path $data "models\$($model[0])"
    New-Item -ItemType Directory -Path $dir -Force | Out-Null
    foreach ($file in 'tokenizer.json','onnx/model_quantized.onnx') {
        $dest = Join-Path $dir ([IO.Path]::GetFileName($file))
        if (!(Test-Path $dest)) {
            curl.exe --fail --location --silent --show-error --retry 3 --output "$dest.partial" "https://huggingface.co/$($model[1])/resolve/$($model[2])/$file"
            if ($LASTEXITCODE) {throw "Download failed for $file"}
            Move-Item -LiteralPath "$dest.partial" -Destination $dest
        }
    }
}

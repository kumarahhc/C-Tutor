# Starts llama.cpp's llama-server on CPU with Qwen3-30B-A3B.
# Usage (PowerShell):  .\start-llm.ps1
#        or           .\start-llm.ps1 -Model D:\models\Qwen3-30B-A3B-Q4_K_M.gguf -Threads 6
param(
    [string]$LlamaDir = "C:\llama",
    [string]$Model    = "C:\models\Qwen3-30B-A3B-Q4_K_M.gguf",
    [int]$Threads     = 0,       # 0 = number of physical cores
    [int]$Context     = 12288,
    [int]$Port        = 8080
)

if ($Threads -le 0) {
    $Threads = (Get-CimInstance Win32_Processor | Measure-Object -Property NumberOfCores -Sum).Sum
}
$server = Join-Path $LlamaDir "llama-server.exe"
if (-not (Test-Path $server)) { Write-Error "llama-server.exe not found in $LlamaDir"; exit 1 }
if (-not (Test-Path $Model))  { Write-Error "Model file not found: $Model"; exit 1 }

Write-Host "Starting llama-server: $Threads threads, context $Context, port $Port"
Write-Host "Loading the model takes a minute. Ready when you see 'server is listening'."
& $server -m $Model --jinja -c $Context -t $Threads -np 1 --host 127.0.0.1 --port $Port

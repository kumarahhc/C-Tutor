# Imports your downloaded Qwen3-30B-A3B GGUF file into Ollama, with the official
# Qwen3 chat template, so that thinking mode on/off works.
#
# Usage (PowerShell, in the c_eval_agent folder):
#   powershell -ExecutionPolicy Bypass -File .\setup-ollama-model.ps1 -Gguf "C:\models\Qwen3-30B-A3B-Q4_K_M.gguf"
param(
    [Parameter(Mandatory = $true)][string]$Gguf,
    [string]$Name    = "qwen3-30b-a3b-local",
    [int]$Context    = 12288      # must match "num_ctx" in config.json
)

$ErrorActionPreference = "Stop"
if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) { Write-Error "ollama not found on PATH"; exit 1 }
$Gguf = (Resolve-Path $Gguf).Path

# 1. Borrow the chat template from the smallest official Qwen3 model (~500 MB).
Write-Host "Downloading qwen3:0.6b (small) to copy its chat template ..."
ollama pull qwen3:0.6b
$base = ollama show qwen3:0.6b --modelfile

# 2. Point the Modelfile at your GGUF and set the context size.
$lines = @()
foreach ($l in ($base -split "`r?`n")) {
    if ($l -match '^FROM ')                 { $lines += "FROM $Gguf"; continue }
    if ($l -match '^PARAMETER num_ctx')     { continue }
    $lines += $l
}
$lines += "PARAMETER num_ctx $Context"
$modelfile = Join-Path $PSScriptRoot "Modelfile.qwen3-local"
[System.IO.File]::WriteAllLines($modelfile, $lines)   # UTF-8 without BOM

# 3. Create the model (Ollama copies the GGUF into its store: needs ~19 GB free disk).
Write-Host "Creating Ollama model '$Name' (copying ~19 GB, a few minutes) ..."
ollama create $Name -f $modelfile

Write-Host ""
Write-Host "Done. Check that 'thinking' is listed under Capabilities:"
ollama show $Name
Write-Host "Optional: remove the helper model with:  ollama rm qwen3:0.6b"

param(
    [string]$Server = "179.253.69.95",
    [string]$User = "root",
    [int]$Port = 22,
    [string]$RemoteDir = "/opt/ai-news-bot",
    [string]$IdentityFile = ""
)

$ErrorActionPreference = "Stop"
$ProjectDir = $PSScriptRoot

$sshArgs = @("-p", "$Port")
$scpArgs = @("-P", "$Port")
if ($IdentityFile) {
    $sshArgs += @("-i", $IdentityFile)
    $scpArgs += @("-i", $IdentityFile)
}

Write-Host "==> Creating remote directory $RemoteDir on ${User}@${Server}..." -ForegroundColor Cyan
& ssh @sshArgs "${User}@${Server}" "mkdir -p $RemoteDir/data"
if ($LASTEXITCODE -ne 0) { throw "SSH mkdir failed" }

Write-Host "==> Uploading project files..." -ForegroundColor Cyan
$itemsToCopy = @("Dockerfile", "docker-compose.yml", "requirements.txt", "sources.yaml", ".env.example", "README.md", "bot", "scripts")
foreach ($item in $itemsToCopy) {
    $localPath = Join-Path $ProjectDir $item
    if (Test-Path $localPath) {
        & scp @scpArgs -r $localPath "${User}@${Server}:${RemoteDir}/"
        if ($LASTEXITCODE -ne 0) { throw "SCP failed for $item" }
    }
}

$localEnv = Join-Path $ProjectDir ".env"
if (Test-Path $localEnv) {
    Write-Host "==> Uploading local .env..." -ForegroundColor Cyan
    & scp @scpArgs $localEnv "${User}@${Server}:${RemoteDir}/.env"
    & ssh @sshArgs "${User}@${Server}" "chmod 600 $RemoteDir/.env"
} else {
    Write-Host "==> Preparing .env from .env.example on server (if missing)..." -ForegroundColor Yellow
    & ssh @sshArgs "${User}@${Server}" "if [ ! -f $RemoteDir/.env ]; then cp $RemoteDir/.env.example $RemoteDir/.env && chmod 600 $RemoteDir/.env; fi"
}

Write-Host "==> Done! On the server run:" -ForegroundColor Green
Write-Host "    ssh -p $Port ${User}@${Server}"
Write-Host "    nano $RemoteDir/.env   # set TELEGRAM_BOT_TOKEN and LLM_API_KEY"
Write-Host "    cd $RemoteDir && docker compose up -d --build && docker compose logs -f"

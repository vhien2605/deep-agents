<#
.SYNOPSIS
  One-shot setup for the VS Code chat extension: builds it, installs it into
  VS Code, records where this repo lives, and prepares the Docker image.
#>
$ErrorActionPreference = "Stop"

$repo = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path

function Need($name, $hint) {
    if (-not (Get-Command $name -ErrorAction SilentlyContinue)) { throw "Thiếu '$name'. $hint" }
}
function Run($label) {
    if ($LASTEXITCODE -ne 0) { throw "Bước '$label' thất bại (mã $LASTEXITCODE)." }
}

Need node "Cài Node.js 18+ từ https://nodejs.org"
Need npm "npm đi kèm Node.js."
Need code "Trong VS Code chạy: Shell Command: Install 'code' command in PATH."

Set-Location $repo
if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Host "Đã tạo .env từ .env.example - hãy điền LLM_API_KEY (và LLM_BASE_URL nếu dùng gateway)."
}

Set-Location (Join-Path $repo "vscode-extension")
# UTF-8 without BOM, so a path with accents survives the round trip.
[IO.File]::WriteAllText((Join-Path (Get-Location) "repo-path.txt"), $repo, (New-Object Text.UTF8Encoding $false))
npm ci;            Run "npm ci"
npm run compile;   Run "npm run compile"
npx vsce package --allow-missing-repository --skip-license; Run "vsce package"
$vsix = Get-ChildItem *.vsix | Sort-Object LastWriteTime -Descending | Select-Object -First 1
code --install-extension $vsix.FullName --force; Run "code --install-extension"

Set-Location $repo
docker version *> $null
if ($LASTEXITCODE -eq 0) {
    docker build -t deepagents-agent -f Dockerfile .; Run "docker build"
} else {
    Write-Host "Docker chưa chạy: hãy bật Docker Desktop. Image sẽ tự build ở tin nhắn đầu tiên."
}

Write-Host ""
Write-Host "Xong. Reload VS Code (Developer: Reload Window), mở thư mục project rồi mở view Unit-test Agent."

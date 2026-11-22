#!/usr/bin/env bash
# One-shot setup for the VS Code chat extension: builds it, installs it into
# VS Code, records where this repo lives, and prepares the Docker image.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

need() { command -v "$1" >/dev/null 2>&1 || { echo "Missing '$1'. $2" >&2; exit 1; }; }
need node "Install Node.js 18+ from https://nodejs.org"
need npm "It ships with Node.js."
need code "In VS Code run: Shell Command: Install 'code' command in PATH."

if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "Created .env from .env.example - fill in LLM_API_KEY (and LLM_BASE_URL if you use a gateway)."
fi

cd vscode-extension
printf '%s' "$REPO" > repo-path.txt
npm ci
npm run compile
npx vsce package --allow-missing-repository --skip-license
code --install-extension "$(ls -t ./*.vsix | head -1)" --force

cd "$REPO"
if command -v docker >/dev/null 2>&1 && docker version >/dev/null 2>&1; then
  docker build -t deepagents-agent -f Dockerfile .
else
  echo "Docker is not running: start it. The image is built automatically on the first chat message."
fi

echo
echo "Done. Reload VS Code (Developer: Reload Window), open a project folder, then open the Unit-test Agent view."

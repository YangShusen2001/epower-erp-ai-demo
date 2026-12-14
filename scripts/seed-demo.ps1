param(
    [string]$SiteName = $(if ($env:ERPNEXT_SITE_NAME) { $env:ERPNEXT_SITE_NAME } else { "erp.localhost" }),
    [string]$AiServiceUrl = $(if ($env:AI_SERVICE_URL) { $env:AI_SERVICE_URL } else { "http://127.0.0.1:8100" })
)

$ErrorActionPreference = "Stop"

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw "Docker is not installed or not in PATH."
}

Write-Host "==> 1/2 Seeding ERPNext 9 RBAC accounts, master data, and 5 demo SO scenarios on site '$SiteName'..." -ForegroundColor Cyan
docker compose exec -T backend bench --site $SiteName execute epower_erp.setup.demo_seed.seed_demo_data
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "==> 2/2 Seeding AI Service engineering knowledge base (RAG)..." -ForegroundColor Cyan
docker compose exec -T ai-service python -m ai_service.seed_knowledge --base-url $AiServiceUrl
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "==> Demo seed completed cleanly!" -ForegroundColor Green

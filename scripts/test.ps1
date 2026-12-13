param(
    [ValidateSet("unit", "container", "all")]
    [string]$Mode = "unit"
)

$ErrorActionPreference = "Stop"

function Run-UnitTests {
    Write-Host "==> Running local Python 3.12 unit tests (zero-container)..." -ForegroundColor Cyan
    pytest -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "==> Running mypy typecheck..." -ForegroundColor Cyan
    mypy apps/epower_erp/epower_erp apps/ai_service/ai_service tests/unit
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "==> Running ruff lint..." -ForegroundColor Cyan
    ruff check apps/epower_erp apps/ai_service tests
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

function Run-ContainerTests {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        throw "Docker is not installed or not in PATH. Install Docker Desktop first."
    }

    $siteName = if ($env:ERPNEXT_SITE_NAME) { $env:ERPNEXT_SITE_NAME } else { "erp.localhost" }
    Write-Host "==> Ensuring allow_tests is enabled for site '$siteName'..." -ForegroundColor Cyan
    docker compose exec -T backend bench --site $siteName set-config -p allow_tests 1
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "==> Running Frappe container bench run-tests for epower_erp on site '$siteName'..." -ForegroundColor Cyan
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $testLines = @()
    docker compose exec -T backend bench --site $siteName run-tests --app epower_erp 2>&1 | ForEach-Object {
        $line = $_.ToString()
        $testLines += $line
        Write-Host $line
    }
    $benchExit = $LASTEXITCODE
    $ErrorActionPreference = $prevPref
    $testOutput = $testLines -join "`n"
    if ($benchExit -ne 0 -or $testOutput -match "FAILED \(" -or $testOutput -notmatch "(?m)^OK$") {
        exit 1
    }
}

switch ($Mode) {
    "unit" {
        Run-UnitTests
    }
    "container" {
        Run-ContainerTests
    }
    "all" {
        Run-UnitTests
        Run-ContainerTests
    }
}

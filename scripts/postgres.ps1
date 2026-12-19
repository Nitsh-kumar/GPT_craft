#requires -Version 7.2
[CmdletBinding()]
param(
    [ValidateSet('Dev', 'Test', 'Verify')]
    [string]$Mode = 'Dev'
)

$ErrorActionPreference = 'Stop'
$podman = (Get-Command podman -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source
if (!$podman -and $IsWindows) { $podman = "$env:LOCALAPPDATA/Programs/Podman/podman.exe" }
if (!$podman -or !(Test-Path -LiteralPath $podman)) { throw 'Install Podman first.' }

function Invoke-PostgresPodman {
    & $podman @args
    if ($LASTEXITCODE -ne 0) { throw "Podman $($args[0]) failed ($LASTEXITCODE)" }
}

function New-LocalPassword {
    [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(24))
}

$testing = $Mode -ne 'Dev'
$name = if ($testing) { "gptcraft-test-$([guid]::NewGuid().ToString('N'))" } else { 'gptcraft-postgres' }
$db = if ($testing) { 'gptcraft_test' } else { 'gptcraft' }
$oldTest = $env:GPTCRAFT_TEST_DATABASE_URL
$oldPassword = $env:POSTGRES_PASSWORD
$oldAppPassword = $env:GPTCRAFT_DB_PASSWORD
$created = $false
try {
    Invoke-PostgresPodman info --format '{{.Host.OS}}' | Out-Null
    & $podman container exists $name
    if ($LASTEXITCODE -eq 0) {
        $label = Invoke-PostgresPodman inspect --format '{{index .Config.Labels "gptcraft.postgres"}}' $name
        if ($testing -or $label -ne 'dev16') { throw "Refusing to reuse unrelated container $name" }
        Invoke-PostgresPodman start $name | Out-Null
    } elseif ($LASTEXITCODE -eq 1) {
        [string[]]$options = if ($testing) {
            @('--rm')
        } else {
            & $podman volume exists gptcraft-pg16
            if ($LASTEXITCODE -ne 1) { throw 'Cannot safely create gptcraft-pg16. Check for an existing volume before proceeding.' }
            @('--label', 'gptcraft.postgres=dev16', '--volume', 'gptcraft-pg16:/var/lib/postgresql/data')
        }
        $env:POSTGRES_PASSWORD = New-LocalPassword
        $env:GPTCRAFT_DB_PASSWORD = New-LocalPassword
        Invoke-PostgresPodman run -d --name $name @options --memory 384m --cpus 1 `
            --publish 127.0.0.1::5432 --env POSTGRES_PASSWORD --env GPTCRAFT_DB_PASSWORD `
            --env "POSTGRES_DB=$db" docker.io/library/postgres:16-alpine `
            -c shared_buffers=32MB -c work_mem=2MB -c max_connections=40 | Out-Null
        $created = $true
    } else {
        throw 'Could not check Podman containers.'
    }
    $env:POSTGRES_PASSWORD = $oldPassword
    $env:GPTCRAFT_DB_PASSWORD = $oldAppPassword

    # The temporary init server listens on a Unix socket only.
    $deadline = [datetime]::UtcNow.AddSeconds(90)
    do {
        & $podman exec $name pg_isready -q -h 127.0.0.1 -U postgres -d $db
        if ($LASTEXITCODE -eq 0) { break }
        if ([datetime]::UtcNow -ge $deadline) { throw "PostgreSQL startup timed out in $name" }
        Start-Sleep -Seconds 1
    } while ($true)

    $password = Invoke-PostgresPodman exec $name printenv GPTCRAFT_DB_PASSWORD
    if ($password -notmatch '^[A-F0-9]{48}$') { throw 'Unexpected database credential format.' }
    if ($env:GITHUB_ACTIONS -eq 'true') { Write-Host "::add-mask::$password" }
    if ($created) {
        # Initialize a non-superuser owner. Never alter credentials in an existing database.
        "CREATE ROLE gptcraft LOGIN PASSWORD '$password'; ALTER DATABASE $db OWNER TO gptcraft;" |
            & $podman exec -i $name psql -X -v ON_ERROR_STOP=1 -U postgres -d $db | Out-Null
        if ($LASTEXITCODE) { throw 'Could not initialize database owner.' }
    }
    Invoke-PostgresPodman exec $name sh -c 'PGPASSWORD="$GPTCRAFT_DB_PASSWORD" psql -X -h 127.0.0.1 -U gptcraft -d "$POSTGRES_DB" -c "SELECT current_database(), current_user;"'
    $endpoint = Invoke-PostgresPodman port $name 5432/tcp
    if ($endpoint -notmatch '^127\.0\.0\.1:\d+$') { throw 'Expected a loopback-only database port.' }
    $url = "postgresql://gptcraft:$password@$endpoint/$db"
    Write-Host "PostgreSQL 16 ready on $endpoint ($db)"
    if (!$testing) {
        $env:DATABASE_URL = $url
        return
    }
    $env:GPTCRAFT_TEST_DATABASE_URL = $url
    if ($Mode -eq 'Verify') {
        & "$PSScriptRoot/verify.ps1"
    } else {
        Push-Location "$PSScriptRoot/../backend"
        try {
            uv run --locked python -m pytest -q
            if ($LASTEXITCODE) { throw "Backend tests failed ($LASTEXITCODE)" }
        } finally { Pop-Location }
    }
} finally {
    $env:POSTGRES_PASSWORD = $oldPassword
    $env:GPTCRAFT_DB_PASSWORD = $oldAppPassword
    $env:GPTCRAFT_TEST_DATABASE_URL = $oldTest
    if ($testing -and $created) { Invoke-PostgresPodman rm -f $name | Out-Null }
}

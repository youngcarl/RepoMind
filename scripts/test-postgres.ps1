# Start an ephemeral PostgreSQL instance on a random loopback port. No bind mount.
param([switch]$All)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)
$py = Join-Path $pwd '.venv/Scripts/python.exe'
$env:POSTGRES_PASSWORD = [guid]::NewGuid().ToString('n')
$id = docker run -d --rm --pull never --memory=384m --cpus=1 --name "repomind-ci-$([guid]::NewGuid().ToString('n').Substring(0,10))" -e POSTGRES_PASSWORD -e POSTGRES_DB=repomind -p 127.0.0.1::5432 postgres:17-alpine
if ($LASTEXITCODE -or $id -notmatch "^[a-f0-9]{64}$") {throw 'PostgreSQL start failed. Pull postgres:17-alpine first.'}
try {
    $port = (docker port $id 5432/tcp).Split(':')[-1]
    $env:REPOMIND_TEST_PG = "postgresql+psycopg://postgres:$($env:POSTGRES_PASSWORD)@127.0.0.1:$port/repomind"
    for ($i=0; $i -lt 40; $i++) {
        docker exec $id pg_isready -q -h 127.0.0.1 -U postgres
        if (!$LASTEXITCODE) {break}
        Start-Sleep -Milliseconds 400
    }
    if ($LASTEXITCODE) { throw 'Startup timed out' }
    $target = if ($All) { 'api/tests' } else { 'api/tests/test_postgres.py' }
    & $py -m pytest $target -q --tb=short
    if ($LASTEXITCODE) {throw 'PostgreSQL integration test failed'}
} finally {
    docker stop -t 2 $id | Out-Null
    Remove-Item -LiteralPath Env:REPOMIND_TEST_PG,Env:POSTGRES_PASSWORD -ErrorAction SilentlyContinue
}

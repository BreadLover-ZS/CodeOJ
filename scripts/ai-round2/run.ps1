Set-Location -LiteralPath $PSScriptRoot -ErrorAction Stop
$project = "ojr2" + [guid]::NewGuid().ToString("N").Substring(0,12)
$log = Join-Path $PSScriptRoot "result-$project.txt"
$env:COMPOSE_DISABLE_ENV_FILE = "1"
$env:COMPOSE_ANSI = "never"
$env:BUILDKIT_PROGRESS = "plain"
foreach ($name in "AI_PASSWORD","BUSINESS_PASSWORD","MQ_PASSWORD","AI_INNER_AUTH_SECRET","OTHER_SECRET") {
    Set-Item "Env:$name" ([guid]::NewGuid().ToString("N"))
}
function Record-Line($line) {
    $line | Tee-Object -FilePath $log -Append -ErrorAction Stop
}
function Invoke-Compose {
    Record-Line "docker compose -p $project -f compose.yaml $args"
    & docker compose -p $project -f compose.yaml @args 2>&1 |
        ForEach-Object { "$_" } | Tee-Object -FilePath $log -Append -ErrorAction Stop
    if ($LASTEXITCODE -ne 0) { throw "Compose exit $LASTEXITCODE" }
}
$started = $false
$rc = 1
try {
    Record-Line "CodeOJ Round 2 | $project | $(Get-Date -Format o)"
    Record-Line "Log: $log"
    $os = docker info --format '{{.OSType}}' 2>&1
    if ($LASTEXITCODE -ne 0 -or $os -notcontains "linux") { throw "Start Docker Desktop in Linux containers mode. $os" }
    Invoke-Compose version
    Invoke-Compose config --quiet
    Invoke-Compose build
    $started = $true
    Invoke-Compose up -d --wait java business mq mysql redis vector
    Invoke-Compose run --rm --no-deps -T check
    foreach ($marker in @("J01 PASS","J02 PASS","J03 PASS","J04 PASS","J05 PASS","J06 PASS","J07 PASS","ROUND2 PASS")) {
        if (!(Select-String -LiteralPath $log -SimpleMatch $marker -Quiet)) { throw "Missing $marker" }
    }
    $rc = 0
} catch {
    Record-Line "NOT PASSED | $_"
    if ($started) {
        try { Invoke-Compose ps -a } catch { Record-Line "$_" }
        try { Invoke-Compose logs --no-color --tail 180 java } catch { Record-Line "$_" }
    }
} finally {
    if ($started) {
        try { Invoke-Compose down -v --remove-orphans --rmi local }
        catch { Record-Line "CLEANUP FAILED | $_"; $rc = 2 }
    }
}
Record-Line "ROUND2 EXIT $rc | $(Get-Date -Format o)"
exit $rc

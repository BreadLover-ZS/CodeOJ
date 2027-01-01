# 检查第三轮独立联调环境
param([Parameter(Mandatory=$true)][string]$RunDir)
$ErrorActionPreference = 'Stop'
$state = Get-Content -LiteralPath (Join-Path $RunDir 'state.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$checks = @()
function Add-Check([string]$Name, [bool]$Ok, [string]$Detail = '') {
  $script:checks += [pscustomobject]@{ name = $Name; ok = $Ok; detail = $Detail }
}
foreach ($pair in @(
  @('gateway', "http://127.0.0.1:$($state.ports.GATEWAY_PORT)/api/question/list/page/vo"),
  @('ai_readyz', "http://127.0.0.1:$($state.aiPort)/readyz"),
  @('ai_healthz', "http://127.0.0.1:$($state.aiPort)/healthz"),
  @('ai_metrics', "http://127.0.0.1:$($state.aiPort)/metrics"),
  @('mock_model', "http://127.0.0.1:$($state.mockModelPort)/healthz"),
  @('frontend', "$($state.frontendUrl)/")
)) {
  try {
    if ($pair[0] -eq 'gateway') {
      $r = Invoke-WebRequest -Uri $pair[1] -Method Post -ContentType 'application/json' -Body '{"current":1,"pageSize":1}' -UseBasicParsing -TimeoutSec 5
    } else {
      $r = Invoke-WebRequest -Uri $pair[1] -UseBasicParsing -TimeoutSec 5
    }
    Add-Check $pair[0] ($r.StatusCode -eq 200) "http $($r.StatusCode)"
  } catch { Add-Check $pair[0] $false $_.Exception.Message }
}
$rows = docker ps --filter "label=com.docker.compose.project=$($state.project)" --format '{{.Names}}|{{.Status}}'
Add-Check 'containers_running' (($rows | Measure-Object).Count -ge 8) (($rows -join '; '))
$checks | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath (Join-Path $RunDir 'check-result.json') -Encoding UTF8
$checks | Format-Table -AutoSize
if ($checks | Where-Object { -not $_.ok }) { exit 1 }

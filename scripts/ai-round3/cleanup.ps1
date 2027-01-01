# 清理本轮创建的独立环境（只操作 state.json 中记录的 compose 项目与进程）
param([Parameter(Mandatory=$true)][string]$RunDir)
$ErrorActionPreference = 'Stop'
$stateFile = Join-Path $RunDir 'state.json'
$credFile = Join-Path $RunDir 'credentials.json'
if (-not (Test-Path -LiteralPath $stateFile)) { throw "未找到 state.json: $RunDir" }
$state = Get-Content -LiteralPath $stateFile -Raw -Encoding UTF8 | ConvertFrom-Json
foreach ($pidName in 'frontendPid', 'aiPid', 'mockPid', 'proxyPid') {
  $procId = $state.$pidName
  if ($procId) {
    & taskkill /PID ([int]$procId) /T /F *> $null
    try { Stop-Process -Id ([int]$procId) -Force -ErrorAction Stop } catch {}
  }
}
# npx/Windows 包装进程退出后可能留下同端口的 node 子进程；仅按本轮 state 端口精确清理
if ($state.frontendPort) {
  $frontPort = [int]$state.frontendPort
  Get-CimInstance Win32_Process -Filter "Name='node.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -match 'vue-cli-service' -and $_.CommandLine -match "--port\s+$frontPort(\s|$)" } |
    ForEach-Object { & taskkill /PID $_.ProcessId /T /F *> $null }
}
if ($state.project -notlike 'codeoj-ai-r3-*') { throw "拒绝清理非本轮项目: $($state.project)" }
# docker compose 解析 compose.yaml 需要完整环境变量；从本地凭据/状态重建，避免遗漏 :? 校验或误清其他项目
if (Test-Path -LiteralPath $credFile) {
  $c = Get-Content -LiteralPath $credFile -Raw -Encoding UTF8 | ConvertFrom-Json
  $env:MYSQL_ROOT_PASSWORD = $c.mysqlRoot
  $env:MYSQL_PASSWORD = $c.mysqlPassword
  $env:REDIS_PASSWORD = $c.redisPassword
  $env:RABBITMQ_PASSWORD = $c.rabbitPassword
  $env:INNER_AUTH_SECRET = $c.innerSecret
  $env:AI_INNER_AUTH_SECRET = $c.aiSecret
  $env:SANDBOX_AUTH_SECRET = $c.sandboxSecret
} else {
  throw "未找到 credentials.json，无法重建 compose 环境: $RunDir"
}
$env:AI_TUTORING_ENABLED = if ($env:AI_TUTORING_ENABLED) { $env:AI_TUTORING_ENABLED } else { 'true' }
$env:AI_SERVICE_URL = "http://host.docker.internal:$($state.aiPort)"
$isolationImage = ''
try { $isolationImage = (& docker image inspect codeoj-isolation:local --format '{{.Id}}' 2>$null | Out-String).Trim() } catch {}
if ($isolationImage) { $env:ISOLATION_IMAGE = $isolationImage }
foreach ($p in $state.ports.PSObject.Properties) { Set-Item "Env:$($p.Name)" ([string]$p.Value) }
& docker compose -p $state.project -f $state.composeFile down -v --remove-orphans
if ($LASTEXITCODE -ne 0) { throw "docker compose down 失败: exit $LASTEXITCODE" }
"cleaned $($state.project)"

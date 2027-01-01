# 启动 CodeOJ AI 第三轮独立联调环境
param(
  [string]$Timestamp = (Get-Date -Format 'yyyyMMdd-HHmmss'),
  [int]$MysqlPort = 13307,
  [int]$RedisPort = 16380,
  [int]$RabbitMqPort = 15673,
  [int]$RabbitMqMgmtPort = 15674,
  [int]$NacosPort = 18848,
  [int]$QdrantPort = 16333,
  [int]$GatewayPort = 18101,
  [int]$UserPort = 18102,
  [int]$QuestionPort = 18103,
  [int]$JudgePort = 18104,
  [int]$SandboxPort = 18090,
  [int]$AiPort = 18092,
  [int]$MockModelPort = 18093,
  [int]$FrontendPort = 18080,
  [switch]$SkipFrontend
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$aiRoot = Join-Path $root 'codeoj-ai-service'
$runDir = Join-Path $root "outputs\local\round3\$Timestamp"
$logDir = Join-Path $runDir 'logs'
$stateFile = Join-Path $runDir 'state.json'
New-Item -ItemType Directory -Force -Path $runDir, $logDir | Out-Null
$composeFile = Join-Path $PSScriptRoot 'compose.yaml'
$project = "codeoj-ai-r3-$($Timestamp.Replace('-', ''))"
$python = Join-Path $aiRoot '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { throw "缺少 Python 虚拟环境: $python" }

function Write-Log([string]$Name, [string]$Text) {
  Add-Content -LiteralPath (Join-Path $logDir $Name) -Value $Text -Encoding UTF8
}
function Invoke-Step([string]$Name, [scriptblock]$Action) {
  Write-Log 'start.log' "STEP $Name $(Get-Date -Format o)"
  & $Action
  if ($LASTEXITCODE -and $LASTEXITCODE -ne 0) { throw "$Name failed: exit $LASTEXITCODE" }
}
function Wait-Http([string]$Url, [int]$TimeoutSeconds = 120, [string]$Expect = '', [string]$Method = 'Get', [string]$Body = '') {
  $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
  while ((Get-Date) -lt $deadline) {
    try {
      $params = @{ Uri = $Url; UseBasicParsing = $true; TimeoutSec = 5; Method = $Method }
      if ($Body) { $params.Body = $Body; $params.ContentType = 'application/json' }
      $resp = Invoke-WebRequest @params
      if ($resp.StatusCode -ge 200 -and $resp.StatusCode -lt 400) {
        if (-not $Expect -or $resp.Content -match $Expect) { return $resp }
      }
    } catch { Start-Sleep -Milliseconds 800 }
  }
  throw "等待超时: $Url"
}
function Ensure-Image([string]$Image, [string]$Module, [string]$Dockerfile) {
  docker image inspect $Image *> $null
  if ($LASTEXITCODE -eq 0) { return }
  $target = Join-Path $root "codeoj-backend\$Module\target"
  $jar = Get-ChildItem -LiteralPath $target -Filter '*.jar' -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -notmatch 'original|sources|javadoc' } | Select-Object -First 1
  if (-not $jar) { throw "缺少构建产物: $target\*.jar，请先执行 mvn clean package -DskipTests -Dmaven.compiler.release=8" }
  docker build -f $Dockerfile --build-arg "JAR_FILE=$($jar.Name)" -t $Image $target
  if ($LASTEXITCODE -ne 0) { throw "构建镜像失败: $Image" }
}

# 1. Docker 与镜像
$os = docker info --format '{{.OSType}}' 2>$null
if ($LASTEXITCODE -ne 0 -or $os -ne 'linux') { throw 'Docker Desktop 未运行或不是 Linux 容器模式' }
$gitHead = (git -C $root rev-parse HEAD)
$gitStatus = (git -C $root status --short) -join "`n"
Ensure-Image 'codeoj-ai-user:local' 'codeoj-backend-user-service' (Join-Path $PSScriptRoot 'Dockerfile.backend')
Ensure-Image 'codeoj-ai-question:local' 'codeoj-backend-question-service' (Join-Path $PSScriptRoot 'Dockerfile.backend')
Ensure-Image 'codeoj-ai-judge:local' 'codeoj-backend-judge-service' (Join-Path $PSScriptRoot 'Dockerfile.backend')
Ensure-Image 'codeoj-ai-gateway:local' 'codeoj-backend-gateway' (Join-Path $PSScriptRoot 'Dockerfile.backend')
Ensure-Image 'codeoj-ai-codesandbox:isolated' 'codeoj-backend-codesandbox' (Join-Path $PSScriptRoot 'Dockerfile.codesandbox')
docker image inspect 'codeoj-isolation:local' *> $null
if ($LASTEXITCODE -ne 0) {
  docker build -f (Join-Path $root 'codeoj-backend\codeoj-backend-codesandbox\isolation\Dockerfile') -t 'codeoj-isolation:local' (Join-Path $root 'codeoj-backend\codeoj-backend-codesandbox')
  if ($LASTEXITCODE -ne 0) { throw '构建隔离镜像 codeoj-isolation:local 失败' }
}
$isolationImage = (docker image inspect 'codeoj-isolation:local' --format '{{.Id}}').Trim()
$protocol = (docker image inspect 'codeoj-isolation:local' --format '{{index .Config.Labels "codeoj.isolation.protocol"}}').Trim()
if ($protocol -ne '1') { throw "隔离镜像缺少 protocol=1 标签: $protocol" }

# 2. 独立凭据（仅保存在当前进程，不写入日志）
$mysqlRoot = [guid]::NewGuid().ToString('N').Substring(0, 20)
$mysqlPassword = [guid]::NewGuid().ToString('N').Substring(0, 20)
$redisPassword = [guid]::NewGuid().ToString('N').Substring(0, 20)
$rabbitPassword = [guid]::NewGuid().ToString('N').Substring(0, 20)
$innerSecret = [guid]::NewGuid().ToString('N')
$aiSecret = [guid]::NewGuid().ToString('N')
$sandboxSecret = [guid]::NewGuid().ToString('N')
$env:MYSQL_ROOT_PASSWORD = $mysqlRoot
$env:MYSQL_PASSWORD = $mysqlPassword
$env:REDIS_PASSWORD = $redisPassword
$env:RABBITMQ_PASSWORD = $rabbitPassword
$env:INNER_AUTH_SECRET = $innerSecret
$env:AI_INNER_AUTH_SECRET = $aiSecret
$env:SANDBOX_AUTH_SECRET = $sandboxSecret
$env:ISOLATION_IMAGE = $isolationImage
$env:AI_SERVICE_URL = "http://host.docker.internal:$AiPort"
$portMap = @{
  MYSQL_PORT = $MysqlPort; REDIS_PORT = $RedisPort; RABBITMQ_PORT = $RabbitMqPort
  RABBITMQ_MGMT_PORT = $RabbitMqMgmtPort; NACOS_PORT = $NacosPort; QDRANT_PORT = $QdrantPort
  GATEWAY_PORT = $GatewayPort; USER_PORT = $UserPort; QUESTION_PORT = $QuestionPort
  JUDGE_PORT = $JudgePort; SANDBOX_PORT = $SandboxPort; FRONTEND_PORT = $FrontendPort
}
foreach ($key in $portMap.Keys) { Set-Item "Env:$key" ([string]$portMap[$key]) }

function Invoke-Compose([string[]]$ComposeArgs) {
  & docker compose -p $project -f $composeFile @ComposeArgs 2>&1 |
    ForEach-Object { Write-Log 'compose.log' "$_" }
  if ($LASTEXITCODE -ne 0) { throw "docker compose $($ComposeArgs -join ' ') 失败" }
}

try {
  Invoke-Compose @('config', '--quiet')
  Invoke-Compose @('up', '-d', '--wait', 'mysql', 'redis', 'mq', 'qdrant')
  Invoke-Compose @('up', '-d', 'nacos')
  Wait-Http "http://127.0.0.1:$NacosPort/nacos/v1/console/health/readiness" 150 'OK' | Out-Null
  Start-Sleep -Seconds 5
  Wait-Http "http://127.0.0.1:$QdrantPort/readyz" 60 | Out-Null

  # 3. 初始化业务库（create_table + V001~V006）与独立 AI 库
  $mysqlId = (& docker compose -p $project -f $composeFile ps -q mysql).Trim()
  if (-not $mysqlId) { throw '未找到 mysql 容器' }
  & docker cp (Join-Path $root 'codeoj-backend\mysql-init') "${mysqlId}:/init" *> $null
  if ($LASTEXITCODE -ne 0) { throw '复制初始化 SQL 失败' }
  & docker exec -e "MYSQL_PWD=$mysqlRoot" $mysqlId sh -c 'mysql -uroot --default-character-set=utf8mb4 < /init/create_table.sql' 2>&1 |
    ForEach-Object { Write-Log 'mysql-init.log' "$_" }
  if ($LASTEXITCODE -ne 0) { throw 'create_table.sql 执行失败' }
  foreach ($sql in (Get-ChildItem (Join-Path $root 'codeoj-backend\mysql-init\migrations') -Filter 'V*.sql' | Sort-Object Name)) {
    $sqlPath = "/init/migrations/$($sql.Name)"
    & docker exec -e "MYSQL_PWD=$mysqlRoot" $mysqlId sh -c "mysql -uroot -D codeoj --default-character-set=utf8mb4 < $sqlPath" 2>&1 |
      ForEach-Object { Write-Log 'mysql-init.log' "$_" }
    if ($LASTEXITCODE -ne 0) { throw "迁移执行失败: $($sql.Name)" }
  }
  $aiDbSql = "CREATE DATABASE IF NOT EXISTS codeoj_ai CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci; GRANT ALL PRIVILEGES ON codeoj_ai.* TO 'codeoj_ai'@'%'; FLUSH PRIVILEGES;"
  & docker exec -e "MYSQL_PWD=$mysqlRoot" $mysqlId mysql -uroot --default-character-set=utf8mb4 -e $aiDbSql *> $null
  if ($LASTEXITCODE -ne 0) { throw '创建 codeoj_ai 数据库失败' }

  # 4. AI 库 Alembic（环境变量覆盖 .env，不修改本机 .env）
  $env:MYSQL_HOST = '127.0.0.1'
  $env:MYSQL_PORT = [string]$MysqlPort
  $env:MYSQL_USER = 'codeoj_ai'
  $env:MYSQL_PASSWORD = $mysqlPassword
  $env:MYSQL_DATABASE = 'codeoj_ai'
  Push-Location $aiRoot
  try {
    & $python -m alembic upgrade head *>> (Join-Path $logDir 'alembic.log')
    if ($LASTEXITCODE -ne 0) { throw 'Alembic 迁移失败' }

    $env:QDRANT_URL = "http://127.0.0.1:$QdrantPort"
    $env:QDRANT_API_KEY = ''
    $env:REDIS_URL = "redis://:$redisPassword@127.0.0.1:$RedisPort/0"
    $env:RABBITMQ_URL = "amqp://codeoj_ai:${rabbitPassword}@127.0.0.1:$RabbitMqPort/"
    $env:JAVA_BASE_URL = "http://127.0.0.1:$QuestionPort/api/question"
    $env:MODEL_BASE_URL = "http://127.0.0.1:$MockModelPort/v1"
    $env:MODEL_API_KEY = 'controlled-local'
    $env:MODEL_NAME = 'controlled-r3a'
    $env:MODEL_TOKENIZER = 'deepseek_v4'
    $env:AI_TUTORING_ENABLED = 'true'
    $env:HOST = '127.0.0.1'
    $env:PORT = [string]$AiPort

    # 5. 构建独立测试索引（保留 .env 中真实 Embedding 配置）
    & $python -m app.rag.index_cli build --index-version v1 *> (Join-Path $logDir 'index-build.log')
    if ($LASTEXITCODE -ne 0) { throw '知识索引构建失败，详见 index-build.log' }
  } finally { Pop-Location }

  Invoke-Compose @('up', '-d', 'user', 'question', 'judge', 'gateway')
  Wait-Http "http://127.0.0.1:$GatewayPort/api/question/list/page/vo" 150 'code' 'Post' '{"current":1,"pageSize":1}' | Out-Null
  # Nacos gRPC 在 HTTP readiness 之后才完全可用；先启动慢初始化的 Java 服务，再启动快速注册的沙箱
  Invoke-Compose @('up', '-d', 'sandbox')
  $deadline = (Get-Date).AddSeconds(60)
  while ((Get-Date) -lt $deadline) {
    try {
      $client = [System.Net.Sockets.TcpClient]::new()
      $client.Connect('127.0.0.1', $SandboxPort)
      $client.Close()
      break
    } catch { Start-Sleep -Milliseconds 500 }
  }
  Start-Sleep -Seconds 2

  # 6. 启动受控模型与 Python Worker
  $mockOut = Join-Path $logDir 'mock-model.out.log'; $mockErr = Join-Path $logDir 'mock-model.err.log'
  $mock = Start-Process -FilePath $python -ArgumentList @((Join-Path $PSScriptRoot 'mock_model.py'), '--port', "$MockModelPort", '--log', (Join-Path $logDir 'mock-model.jsonl')) -WorkingDirectory $env:TEMP -WindowStyle Hidden -PassThru -RedirectStandardOutput $mockOut -RedirectStandardError $mockErr
  Wait-Http "http://127.0.0.1:$MockModelPort/healthz" 30 'ok' | Out-Null

  $aiOut = Join-Path $logDir 'ai-service.out.log'; $aiErr = Join-Path $logDir 'ai-service.err.log'
  $aiProc = Start-Process -FilePath $python -ArgumentList @('-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', "$AiPort") -WorkingDirectory $aiRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput $aiOut -RedirectStandardError $aiErr
  Wait-Http "http://127.0.0.1:$AiPort/readyz" 90 'ready' | Out-Null

  # 7. 启动前端
  $frontProc = $null
  if (-not $SkipFrontend) {
    $env:VUE_APP_API_BASE_URL = "http://localhost:$GatewayPort"
    $frontOut = Join-Path $logDir 'frontend.out.log'; $frontErr = Join-Path $logDir 'frontend.err.log'
    $frontProc = Start-Process -FilePath 'npx.cmd' -ArgumentList @('vue-cli-service', 'serve', '--port', "$FrontendPort", '--skip-plugins', 'eslint') -WorkingDirectory (Join-Path $root 'codeoj-frontend') -WindowStyle Hidden -PassThru -RedirectStandardOutput $frontOut -RedirectStandardError $frontErr
    Wait-Http "http://127.0.0.1:$FrontendPort/" 180 | Out-Null
  }

  # 8. 种子数据：两个普通用户、管理员与多组 A+B 题目
  $seedEnv = @{
    GATEWAY_URL = "http://127.0.0.1:$GatewayPort"
    MYSQL_HOST = '127.0.0.1'; MYSQL_PORT = [string]$MysqlPort; MYSQL_USER = 'codeoj_ai'
    MYSQL_PASSWORD = $mysqlPassword; MYSQL_ROOT_PASSWORD = $mysqlRoot; MYSQL_DATABASE = 'codeoj'
    RUN_SUFFIX = $Timestamp.Replace('-', '').Substring($Timestamp.Replace('-', '').Length - 6)
    RUN_DIR = $runDir
  }
  foreach ($k in $seedEnv.Keys) { Set-Item "Env:$k" ([string]$seedEnv[$k]) }
  & $python (Join-Path $PSScriptRoot 'seed.py') *> (Join-Path $logDir 'seed.log')
  if ($LASTEXITCODE -ne 0) { throw '种子数据初始化失败，详见 seed.log' }

  $state = [ordered]@{
    timestamp = $Timestamp; project = $project; runDir = $runDir
    composeFile = $composeFile; aiPid = $aiProc.Id; mockPid = $mock.Id
    frontendPid = if ($frontProc) { $frontProc.Id } else { $null }
    ports = $portMap; aiPort = $AiPort; mockModelPort = $MockModelPort; frontendPort = $FrontendPort
    gatewayUrl = "http://127.0.0.1:$GatewayPort"; frontendUrl = "http://localhost:$FrontendPort"
  }
  $state | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $stateFile -Encoding UTF8
  [ordered]@{
    mysqlRoot = $mysqlRoot; mysqlPassword = $mysqlPassword; redisPassword = $redisPassword
    rabbitPassword = $rabbitPassword; innerSecret = $innerSecret; aiSecret = $aiSecret; sandboxSecret = $sandboxSecret
  } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $runDir 'credentials.json') -Encoding UTF8

  $manifest = [ordered]@{
    timestamp = $Timestamp; commit = $gitHead; gitStatus = $gitStatus
    modelMode = 'controlled-r3a'; modelName = 'controlled-r3a'; promptVersion = 'tutoring-v2'; planPromptVersion = 'plan-v2'
    embeddingModel = 'from .env (not logged)'; indexVersion = 'v1'; indexAlias = 'knowledge_active'
    isolationImage = $isolationImage; isolationProtocol = $protocol
    datasets = @{
      samples_60 = (Get-FileHash (Join-Path $aiRoot 'evaluation\samples_60.jsonl') -Algorithm SHA256).Hash
      retrieval_queries_30 = (Get-FileHash (Join-Path $aiRoot 'evaluation\retrieval_queries_30.jsonl') -Algorithm SHA256).Hash
    }
    docker = @{ ostype = $os; compose = (docker compose version) }
    ports = $portMap; frontendUrl = "http://localhost:$FrontendPort"; gatewayUrl = "http://127.0.0.1:$GatewayPort"
    startedAt = (Get-Date -Format o)
  }
  $manifest | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $runDir 'manifest.json') -Encoding UTF8
  Write-Log 'start.log' "READY $project $runDir"
  [pscustomobject]@{ project = $project; runDir = $runDir; frontend = "http://localhost:$FrontendPort"; gateway = "http://127.0.0.1:$GatewayPort"; ai = "http://127.0.0.1:$AiPort"; state = $stateFile }
} catch {
  Write-Log 'start.log' "FAILED $($_.Exception.Message)"
  throw
}


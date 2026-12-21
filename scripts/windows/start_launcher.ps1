# safkc launcher 启动模板（Windows）。这是**模板**，不是部署副本。
#
# 一、复制到哪里
#   复制到你的工作台目录，例如：
#       Copy-Item scripts\windows\start_launcher.ps1 <工作台>\scripts\
#   Linux/macOS 对等件是 scripts/linux/start_launcher.sh，参数集、提示文案、失败
#   行为与它逐条一致；两处要一起改，否则就是两个真源。
#
# 二、要改哪几个值
#   本脚本不硬编码任何路径，全部走环境变量。只有第一个是必填：
#       $env:SAFKC_WORKBENCH    工作台根，必填。没有它不启动，直接报错退出。
#       $env:SAFKC_AGENT_CONFIG 默认 <根>\config\agent.json（私有配置，加载器自动读）
#       $env:SAFKC_ALLOWLIST    默认 <根>\allowlist.json
#       $env:SAFKC_ENGINE       默认 <根>\engine.json（引擎配置，作为 --config 传入）
#       $env:SAFKC_PYTHON       默认 python
#       $env:SAFKC_CHECKOUT     **开发覆盖项**，默认不设。设了才切到源码检出运行；
#                               不设就用已安装的 wheel（当前目录不需要 super_agent\）
#       $env:SAFKC_MODE         observe（默认，只算不写）或 assist
#       $env:SAFKC_SOURCE       none（默认，不读远端）／fixture／live
#   根和上面这些文件由 `python -m super_agent.cli init --root <根>` 生成。
#   页面端口等引擎级设置写在 engine.json 里（例如 {"workbench_ui": {"port": 58999}}）：
#   写进 agent.json 不生效，那里只映射固定的一组键。
#
# 三、两种运行形态
#   1. 已安装 wheel（默认）：在任意目录都能启动，不要求当前目录有 super_agent\。
#      规则和启动模板由 wheel 随包分发，缺了就是安装损坏（脚本直接报错）。
#   2. 源码检出（开发）：设 SAFKC_CHECKOUT=<检出目录>，脚本在该目录里运行源码。
#      不设 SAFKC_CHECKOUT 时**不会**把当前目录当检出——那是 P0-2 的事故形态：
#      在别的目录启动时误判「不是 super_agent 检出」而拒绝启动。
#
# 四、怎么验证起来了
#   前台跑起来后，另开一个 PowerShell 核对 health.json 三项（Issue #205 的三判据）：
#       $h = Get-Content <根>\data\health.json -Raw | ConvertFrom-Json
#       "pid=$($h.pid) code_commit=$($h.code_commit) degraded=$($h.degraded)"
#     pid        每次启动都变 —— 没变说明还是上一个进程
#     code_commit 与 `git rev-parse --short HEAD` 一致 —— 不一致说明跑的是旧代码
#     degraded   False —— True 说明有问题但循环还在跑
#   wheel 安装没有 git 历史时，code_commit 显示不可用的**原因**（#214），不假装有 commit。
#   停止用 Ctrl-C（前台运行时），日志里应有 `launcher stopped: phase=… stalled=…`。
#
# 用法：$env:SAFKC_WORKBENCH='D:\my_workbench'; .\scripts\start_launcher.ps1
$ErrorActionPreference = 'Stop'

# stderr + exit code, spelled out: ``Write-Error`` under ``Stop`` throws before
# the ``exit`` on the next line, so the caller saw rc=1 instead of the rc=2 the
# .sh twin returns (measured). One helper, so the two scripts cannot drift.
function Fail {
    param([string[]]$Lines)
    foreach ($line in $Lines) { [Console]::Error.WriteLine($line) }
    exit 2
}

# One probe helper for every `python -m` check. Windows PowerShell 5.1 turns a
# native program's stderr into a terminating `NativeCommandError` record that
# cannot be captured reliably (`2>file` measured empty), so `--check` prints its
# failure lines to stdout and this helper reads only stdout plus the exit code.
# Quoting a Python snippet inside PowerShell is where the two templates drift
# apart, so the checks themselves live in `super_agent.package_resources` and
# take one flag.
function Probe {
    param([string]$Flags)
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $text = (& $py -m super_agent.package_resources $Flags 2>$null | Out-String).Trim()
        return @{ code = $LASTEXITCODE; text = $text }
    }
    finally { $ErrorActionPreference = $prev }
}

if (-not $env:SAFKC_WORKBENCH) {
    Fail @(
        'FAILED: SAFKC_WORKBENCH 未设。',
        '  这是工作台根，必须先有它。两步：',
        '    1. 建根：python -m super_agent.cli init --root <工作台目录>',
        "    2. 设变量：`$env:SAFKC_WORKBENCH = '<工作台目录>'",
        '  然后重跑本脚本。只设 --config 不够：根决定运行态落在哪。'
    )
}

$root = $env:SAFKC_WORKBENCH
if (-not (Test-Path -LiteralPath $root -PathType Container)) {
    Fail @("FAILED: SAFKC_WORKBENCH 指向的目录不存在：$root",
           "  先跑 python -m super_agent.cli init --root $root")
}

$py = if ($env:SAFKC_PYTHON) { $env:SAFKC_PYTHON } else { 'python' }
if (-not (Get-Command $py -ErrorAction SilentlyContinue)) {
    Fail @("FAILED: 解释器不存在：$py（用 SAFKC_PYTHON 指定）")
}
$agentConfig = $env:SAFKC_AGENT_CONFIG
$allowlist = $env:SAFKC_ALLOWLIST
if (-not $agentConfig -or -not $allowlist) {
    $derived = $null
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $derived = (& $py -m super_agent.workbench_onboarding --exports $root 2>$null | Out-String)
        $derivedCode = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $prevEap }
    if ($derivedCode -ne 0 -or -not $derived.Trim()) {
        Fail @("FAILED: 无法从 $root 推导默认路径（python -m super_agent.workbench_onboarding --exports）",
               "  解释器：$py；安装损坏时重装 wheel，或用 SAFKC_AGENT_CONFIG／SAFKC_ALLOWLIST 显式给")
    }
    foreach ($line in ($derived -split "`r?`n")) {
        if (-not $line.Trim()) { continue }
        $key, $value = $line.Split('=', 2)
        if ($key -eq 'SAFKC_AGENT_CONFIG' -and -not $agentConfig) { $agentConfig = $value }
        if ($key -eq 'SAFKC_ALLOWLIST' -and -not $allowlist) { $allowlist = $value }
    }
}
# 引擎配置（--config）。**不是** agent.json：agent.json 的键由加载器按固定映射表
# 投影，workbench_ui 这类引擎级段写在那里等于没写（实测：页面腿静默不起、无报错、
# 无 url 文件）。init 生成的是两个文件，这里是第二个。
$engineConfig = if ($env:SAFKC_ENGINE) { $env:SAFKC_ENGINE } else { Join-Path $root 'engine.json' }
foreach ($need in @($agentConfig, $allowlist, $engineConfig)) {
    if (-not (Test-Path -LiteralPath $need -PathType Leaf)) {
        Fail @("FAILED: 缺文件：$need",
               '  init 会生成它；已经 init 过就检查 SAFKC_AGENT_CONFIG／SAFKC_ALLOWLIST／SAFKC_ENGINE 有没有指错')
    }
}

# 形态判定：显式 SAFKC_CHECKOUT 才当源码检出；否则用已安装的 wheel。
# 这里不检查当前目录——在任意 cwd 启动是已安装形态的正常用法。
$checkout = $env:SAFKC_CHECKOUT
if ($checkout) {
    if (-not (Test-Path -LiteralPath (Join-Path $checkout 'super_agent') -PathType Container)) {
        Fail @("FAILED: SAFKC_CHECKOUT=$checkout 不是 super_agent 检出（没有 super_agent\ 目录）。",
               '  这是开发覆盖项：不设它就用已安装的 wheel；要用源码就指到 clone 下来的那个目录')
    }
    $form = "checkout=$checkout"
} else {
    # `--check` 同时证明两件事：包能导入（否则它跑不起来），且随包资源齐全。
    $probe = Probe '--check'
    if ($probe.code -ne 0) {
        Fail @('FAILED: 安装损坏：随包规则或启动模板缺失，或当前解释器里没有 super_agent。',
               "  解释器：$py",
               "  详情：$($probe.text)",
               '  重装 wheel（pip install <wheel>），或用 SAFKC_PYTHON 指向装好它的解释器；',
               '  开发时也可以用 SAFKC_CHECKOUT=<检出目录> 直接跑源码。')
    }
    $form = 'installed wheel'
}

# 版本字段（#214）：没有 git 历史时打印不可用的原因，不假装有 commit。
$version = (Probe '--version').text
if (-not $version) { $version = 'unknown (version probe failed)' }

$mode = if ($env:SAFKC_MODE) { $env:SAFKC_MODE } else { 'observe' }
$source = if ($env:SAFKC_SOURCE) { $env:SAFKC_SOURCE } else { 'none' }

$env:SAFKC_WORKBENCH = $root
$env:SAFKC_AGENT_CONFIG = $agentConfig
$env:SAFKC_ALLOWLIST = $allowlist

Write-Host "launcher root=$root mode=$mode source=$source form=$form version=$version"
Write-Host "launcher agent_config=$agentConfig allowlist=$allowlist engine_config=$engineConfig"
# 前台运行：出错立刻看得见，Ctrl-C 走正常停机路径。要常驻就用计划任务／服务包这一行。
# 只有源码形态才切目录：已安装形态从任意 cwd 启动，切目录反而会改变相对路径的含义。
if ($checkout) { Push-Location $checkout }
try {
    & $py -m super_agent.launcher `
        --mode $mode --source $source `
        --state-dir (Join-Path $root 'data') `
        --config $engineConfig `
        --allowlist $allowlist `
        run
    exit $LASTEXITCODE
}
finally {
    if ($checkout) { Pop-Location }
}

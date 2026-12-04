#!/usr/bin/env bash
# safkc launcher 启动模板（Linux / macOS）。这是**模板**，不是部署副本。
#
# 一、复制到哪里
#   复制到你的工作台目录，例如：
#       cp scripts/linux/start_launcher.sh <工作台>/scripts/
#   Windows 对等件是 scripts/windows/start_launcher.ps1，参数集、提示文案、失败
#   行为与它逐条一致；两处要一起改，否则就是两个真源。
#
# 二、要改哪几个值
#   本脚本不硬编码任何路径，全部走环境变量。只有第一个是必填：
#       SAFKC_WORKBENCH    工作台根，必填。没有它不启动，直接报错退出。
#       SAFKC_AGENT_CONFIG 默认 <根>/config/agent.json（私有配置，加载器自动读）
#       SAFKC_ALLOWLIST    默认 <根>/allowlist.json
#       SAFKC_ENGINE       默认 <根>/engine.json（引擎配置，作为 --config 传入）
#       SAFKC_PYTHON       默认 python3
#       SAFKC_CHECKOUT     默认当前目录（必须是一份 super_agent 检出）
#       SAFKC_MODE         observe（默认，只算不写）或 assist
#       SAFKC_SOURCE       none（默认，不读远端）／fixture／live
#   根和上面这些文件由 `python -m super_agent.cli init --root <根>` 生成。
#   页面端口等引擎级设置写在 engine.json 里（例如 {"workbench_ui": {"port": 58999}}）：
#   写进 agent.json 不生效，那里只映射固定的一组键。
#
# 三、怎么验证起来了
#   前台跑起来后，另开一个终端核对 health.json 三项（Issue #205 的三判据）：
#       python -c "import json,sys; h=json.load(open(sys.argv[1])); print('pid=%s code_commit=%s degraded=%s' % (h.get('pid'), h.get('code_commit'), h.get('degraded')))" \
#           <根>/data/health.json
#     pid        每次启动都变 —— 没变说明还是上一个进程
#     code_commit 与 `git rev-parse --short HEAD` 一致 —— 不一致说明跑的是旧代码
#     degraded   false —— true 说明有问题但循环还在跑
#   Ctrl-C 停机会打一行 `launcher stopped: phase=… stalled=…`。
#
# 用法：SAFKC_WORKBENCH=/path/to/workbench bash scripts/linux/start_launcher.sh
set -euo pipefail

if [ -z "${SAFKC_WORKBENCH:-}" ]; then
    cat >&2 <<'EOF'
FAILED: SAFKC_WORKBENCH 未设。
  这是工作台根，必须先有它。两步：
    1. 建根：python -m super_agent.cli init --root <工作台目录>
    2. 设变量：export SAFKC_WORKBENCH=<工作台目录>
  然后重跑本脚本。只设 --config 不够：根决定运行态落在哪。
EOF
    exit 2
fi

ROOT="${SAFKC_WORKBENCH}"
if [ ! -d "$ROOT" ]; then
    echo "FAILED: SAFKC_WORKBENCH 指向的目录不存在：$ROOT" >&2
    echo "  先跑 python -m super_agent.cli init --root $ROOT" >&2
    exit 2
fi

AGENT_CONFIG="${SAFKC_AGENT_CONFIG:-$ROOT/config/agent.json}"
ALLOWLIST="${SAFKC_ALLOWLIST:-$ROOT/allowlist.json}"
# 引擎配置（--config）。**不是** agent.json：`agent.json` 的键由加载器按固定
# 映射表投影，`workbench_ui` 这类引擎级段写在那里等于没写（实测：页面腿静默不起、
# 无报错、无 url 文件）。init 生成的是两个文件，这里是第二个。
ENGINE_CONFIG="${SAFKC_ENGINE:-$ROOT/engine.json}"
for need in "$AGENT_CONFIG" "$ALLOWLIST" "$ENGINE_CONFIG"; do
    if [ ! -f "$need" ]; then
        echo "FAILED: 缺文件：$need" >&2
        echo "  init 会生成它；已经 init 过就检查 SAFKC_AGENT_CONFIG／SAFKC_ALLOWLIST／SAFKC_ENGINE 有没有指错" >&2
        exit 2
    fi
done

CHECKOUT="${SAFKC_CHECKOUT:-$(pwd)}"
if [ ! -d "$CHECKOUT/super_agent" ]; then
    echo "FAILED: $CHECKOUT 不是 super_agent 检出（没有 super_agent/ 目录）。" >&2
    echo "  用 SAFKC_CHECKOUT 指到 clone 下来的那个目录，或在那个目录里运行本脚本" >&2
    exit 2
fi

PY="${SAFKC_PYTHON:-python3}"
if ! command -v "$PY" >/dev/null 2>&1; then
    echo "FAILED: 解释器不存在：$PY（用 SAFKC_PYTHON 指定）" >&2
    exit 2
fi

MODE="${SAFKC_MODE:-observe}"
SOURCE="${SAFKC_SOURCE:-none}"

export SAFKC_WORKBENCH="$ROOT"
export SAFKC_AGENT_CONFIG="$AGENT_CONFIG"
export SAFKC_ALLOWLIST="$ALLOWLIST"

echo "launcher root=$ROOT mode=$MODE source=$SOURCE checkout=$CHECKOUT"
# 前台运行：出错立刻看得见，Ctrl-C 走正常停机路径。要常驻就用 nohup／systemd 包这一行。
cd "$CHECKOUT"
exec "$PY" -m super_agent.launcher \
    --mode "$MODE" --source "$SOURCE" \
    --state-dir "$ROOT/data" \
    --config "$ENGINE_CONFIG" \
    --allowlist "$ALLOWLIST" \
    run

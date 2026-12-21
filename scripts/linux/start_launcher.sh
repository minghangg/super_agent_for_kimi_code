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
#       SAFKC_CHECKOUT     **开发覆盖项**，默认不设。设了才切到源码检出运行；
#                          不设就用已安装的 wheel（当前目录不需要 super_agent/）
#       SAFKC_MODE         observe（默认，只算不写）或 assist
#       SAFKC_SOURCE       none（默认，不读远端）／fixture／live
#   根和上面这些文件由 `python -m super_agent.cli init --root <根>` 生成。
#   页面端口等引擎级设置写在 engine.json 里（例如 {"workbench_ui": {"port": 58999}}）：
#   写进 agent.json 不生效，那里只映射固定的一组键。
#
# 三、两种运行形态
#   1. 已安装 wheel（默认）：在任意目录都能启动，不要求当前目录有 super_agent/。
#      规则和启动模板由 wheel 随包分发，缺了就是安装损坏（脚本直接报错）。
#   2. 源码检出（开发）：设 SAFKC_CHECKOUT=<检出目录>，脚本在该目录里运行源码。
#      不设 SAFKC_CHECKOUT 时**不会**把当前目录当检出——那是 P0-2 的事故形态：
#      在别的目录启动时误判「不是 super_agent 检出」而拒绝启动。
#
# 四、怎么验证起来了
#   前台跑起来后，另开一个终端核对 health.json 三项（Issue #205 的三判据）：
#       python -c "import json,sys; h=json.load(open(sys.argv[1])); print('pid=%s code_commit=%s degraded=%s' % (h.get('pid'), h.get('code_commit'), h.get('degraded')))" \
#           <根>/data/health.json
#     pid        每次启动都变 —— 没变说明还是上一个进程
#     code_commit 与 `git rev-parse --short HEAD` 一致 —— 不一致说明跑的是旧代码
#     degraded   false —— true 说明有问题但循环还在跑
#   wheel 安装没有 git 历史时，code_commit 显示不可用的**原因**（#214），不假装有 commit。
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

AGENT_CONFIG="${SAFKC_AGENT_CONFIG:-}"
ALLOWLIST="${SAFKC_ALLOWLIST:-}"
PY="${SAFKC_PYTHON:-python3}"
if ! command -v "$PY" >/dev/null 2>&1; then
    echo "FAILED: 解释器不存在：$PY（用 SAFKC_PYTHON 指定）" >&2
    exit 2
fi
# 默认值不在这里拼路径：交给公开推导 `workbench_onboarding`，与加载器同一答案
# （P1-1）。只设 SAFKC_WORKBENCH 就够；显式变量仍优先，作为高级覆盖项。
if [ -z "$AGENT_CONFIG" ] || [ -z "$ALLOWLIST" ]; then
    DERIVED="$("$PY" -m super_agent.workbench_onboarding --exports "$ROOT" 2>/dev/null || true)"
    if [ -z "$DERIVED" ]; then
        echo "FAILED: 无法从 $ROOT 推导默认路径（python -m super_agent.workbench_onboarding --exports）" >&2
        echo "  解释器：$PY；安装损坏时重装 wheel，或用 SAFKC_AGENT_CONFIG／SAFKC_ALLOWLIST 显式给" >&2
        exit 2
    fi
    while IFS='=' read -r key value; do
        value="${value%$'\r'}"
        case "$key" in
            SAFKC_AGENT_CONFIG) [ -n "$AGENT_CONFIG" ] || AGENT_CONFIG="$value" ;;
            SAFKC_ALLOWLIST) [ -n "$ALLOWLIST" ] || ALLOWLIST="$value" ;;
        esac
    done <<< "$DERIVED"
fi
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

# 形态判定：显式 SAFKC_CHECKOUT 才当源码检出；否则用已安装的 wheel。
# 这里不检查当前目录——在任意 cwd 启动是已安装形态的正常用法。
CHECKOUT="${SAFKC_CHECKOUT:-}"
if [ -n "$CHECKOUT" ]; then
    if [ ! -d "$CHECKOUT/super_agent" ]; then
        echo "FAILED: SAFKC_CHECKOUT=$CHECKOUT 不是 super_agent 检出（没有 super_agent/ 目录）。" >&2
        echo "  这是开发覆盖项：不设它就用已安装的 wheel；要用源码就指到 clone 下来的那个目录" >&2
        exit 2
    fi
    FORM="checkout=$CHECKOUT"
else
    # `--check` 同时证明两件事：包能导入（否则它跑不起来），且随包资源齐全。
    # 只读 stdout：`--check` 的失败行也打在 stdout，与 Windows 版逐条一致
    # （PowerShell 5.1 抓不到原生 stderr，实测 `2>file` 得到空文件）。
    if ! DETAIL="$("$PY" -m super_agent.package_resources --check 2>/dev/null)"; then
        {
            echo "FAILED: 安装损坏：随包规则或启动模板缺失，或当前解释器里没有 super_agent。"
            echo "  解释器：$PY"
            echo "  详情：$DETAIL"
            echo "  重装 wheel（pip install <wheel>），或用 SAFKC_PYTHON 指向装好它的解释器；"
            echo "  开发时也可以用 SAFKC_CHECKOUT=<检出目录> 直接跑源码。"
        } >&2
        exit 2
    fi
    FORM="installed wheel"
fi

# 版本字段（#214）：没有 git 历史时打印不可用的原因，不假装有 commit。
VERSION="$("$PY" -m super_agent.package_resources --version 2>/dev/null || true)"
[ -n "$VERSION" ] || VERSION="unknown (version probe failed)"

MODE="${SAFKC_MODE:-observe}"
SOURCE="${SAFKC_SOURCE:-none}"

export SAFKC_WORKBENCH="$ROOT"
export SAFKC_AGENT_CONFIG="$AGENT_CONFIG"
export SAFKC_ALLOWLIST="$ALLOWLIST"

echo "launcher root=$ROOT mode=$MODE source=$SOURCE form=$FORM version=$VERSION"
echo "launcher agent_config=$AGENT_CONFIG allowlist=$ALLOWLIST engine_config=$ENGINE_CONFIG"
# 前台运行：出错立刻看得见，Ctrl-C 走正常停机路径。要常驻就用 nohup／systemd 包这一行。
# 只有源码形态才切目录：已安装形态从任意 cwd 启动，切目录反而会改变相对路径的含义。
if [ -n "$CHECKOUT" ]; then cd "$CHECKOUT"; fi
exec "$PY" -m super_agent.launcher \
    --mode "$MODE" --source "$SOURCE" \
    --state-dir "$ROOT/data" \
    --config "$ENGINE_CONFIG" \
    --allowlist "$ALLOWLIST" \
    run

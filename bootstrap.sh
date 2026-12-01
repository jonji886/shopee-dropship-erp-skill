#!/usr/bin/env bash
# bootstrap.sh — 一条命令把环境跑起来（零上下文启动）
#
# 目标：别人 clone 之后，不需要问作者任何问题，90 秒内看到系统在动。
# 步骤刻意串成「装依赖 → 校验规则 → 跑测试 → 跑评测 → 跑离线演示」，
# 任一步失败立即中断并指出是哪一步——而不是最后给你一句 "something went wrong"。
#
# 用法：
#   ./bootstrap.sh                # 完整：建 venv + 装依赖 + 全部校验
#   ./bootstrap.sh --no-venv      # 用当前 Python，不建 venv
#   ./bootstrap.sh --check-only   # 不装任何东西，只跑校验（CI / 已配好环境时用）
#
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

USE_VENV=1
CHECK_ONLY=0
for arg in "$@"; do
  case "$arg" in
    --no-venv)    USE_VENV=0 ;;
    --check-only) CHECK_ONLY=1 ;;
    -h|--help)    sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "未知参数: $arg" >&2; exit 64 ;;
  esac
done

step() { printf '\n\033[1m[%s/6] %s\033[0m\n' "$1" "$2"; }
ok()   { printf '      \033[32mOK\033[0m  %s\n' "$1"; }
die()  { printf '      \033[31mFAIL\033[0m %s\n' "$1" >&2; exit 1; }

# ---------------------------------------------------------------- 0. Python 版本
step 0 "检查 Python 版本（需 >= 3.11，因为用标准库 tomllib）"
PYBIN="${PYTHON:-python3}"
command -v "$PYBIN" >/dev/null 2>&1 || die "找不到 python3"
PYVER="$("$PYBIN" -c 'import sys;print("%d.%d"%sys.version_info[:2])')"
"$PYBIN" -c 'import sys;sys.exit(0 if sys.version_info>=(3,11) else 1)' \
  || die "Python $PYVER 过低；需要 3.11+（tomllib）"
ok "Python $PYVER"

# ---------------------------------------------------------------- 1. 虚拟环境
step 1 "准备虚拟环境"
if [ "$CHECK_ONLY" = "1" ]; then
  ok "跳过（--check-only）"
elif [ "$USE_VENV" = "1" ]; then
  if [ ! -d .venv ]; then
    "$PYBIN" -m venv .venv || die "python3 -m venv 失败（Debian/Ubuntu 需 apt install python3-venv）"
  fi
  # shellcheck disable=SC1091
  source .venv/bin/activate
  PYBIN="python"
  ok "使用 .venv"
else
  ok "使用系统 Python（--no-venv）"
fi

# ---------------------------------------------------------------- 2. 依赖
step 2 "安装依赖（运行时零第三方依赖，只装 pytest）"
if [ "$CHECK_ONLY" = "1" ]; then
  ok "跳过（--check-only）"
else
  "$PYBIN" -m pip install --quiet --upgrade pip >/dev/null 2>&1 || true
  "$PYBIN" -m pip install --quiet -r requirements.txt || die "pip install 失败（检查网络或离线用 --check-only）"
  ok "pytest 就绪"
fi

# ---------------------------------------------------------------- 3. 规则配置
step 3 "校验规则配置 rules/*.toml"
"$PYBIN" scripts/rules_loader.py check || die "规则配置不合法"
ok "规则可加载"

# ---------------------------------------------------------------- 4. 单元/集成测试
step 4 "跑测试（全部 Mock，零真实写操作）"
# 预建 basetemp：某些受限环境（容器/沙箱）在用 shim 拦截 mkdir 时会抛 EEXIST/EIO，
# 目录先存在就不会走到那条路径。对正常环境无副作用。
mkdir -p .pytest_tmp/bootstrap
"$PYBIN" -m pytest --basetemp=.pytest_tmp/bootstrap >/dev/null \
  || "$PYBIN" -m pytest --basetemp=.pytest_tmp/bootstrap || die "测试未通过"
ok "pytest 全绿"

# ---------------------------------------------------------------- 5. 归因评测
step 5 "跑归因质量评测（写 eval/report.md）"
"$PYBIN" scripts/eval_classify.py --md eval/report.md --json eval/report.json >/dev/null \
  || die "归因评测未达门槛（看 eval/report.md）"
ok "评测达标 → eval/report.md"

# ---------------------------------------------------------------- 6. 离线演示
step 6 "跑离线演示（零网络、零凭证）"
"$PYBIN" scripts/demo_offline.py --all >/dev/null || die "离线演示自检不符"
ok "3 个 case 全部通过"

cat <<'EOF'

────────────────────────────────────────────────────────────
环境就绪。接下来可以：

  python3 scripts/sll.py list                       # 看全部命令
  python3 scripts/sll.py demo --case ip-redline      # 看单个 case 的完整判定过程
  python3 scripts/sll.py doctor                      # 体检真实环境（需要 ERP 登录态）
  python3 scripts/sll.py eval                        # 重跑归因评测

真实链路需要 ERP 登录态（JWT）。没有也不影响上面这些——
离线演示跑的是同一份生产代码，只是输入换成了本地快照。
────────────────────────────────────────────────────────────
EOF

#!/usr/bin/env bash
# 发布本 Skill 到 SkillHub 社区（更新 @user_c864635a/shopee-dropship-erp-skill）
#
# 为什么需要这个脚本：`skillhub publish <dir>` 只排除 .git/.idea/.vscode/node_modules/__pycache__
# 和 *.pyc/.DS_Store/Thumbs.db，**不读 .gitignore**。直接发布仓库根目录会把 .env（AIDGE 密钥）、
# erp_data/（246MB 含手机号）、aibuy_data/、demand_data/ 全部上传，既泄密也超 10MB 上传上限。
# 因此先按白名单 rclone 式拷到临时目录，再发布临时目录。
#
# 用法：
#   scripts/publish_skillhub.sh --dry-run          # 只预检打包，不发 HTTP
#   scripts/publish_skillhub.sh                    # 真发布（版本/元数据取自 SKILL.md front matter）
#   scripts/publish_skillhub.sh --changelog "..."  # 自定义 changelog
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STAGE="$(mktemp -d "${TMPDIR:-/tmp}/skillhub-publish.XXXXXX")"
trap 'rm -rf "$STAGE"' EXIT

# 白名单：只发布源码与文档，不发布运行期数据/凭证/缓存
INCLUDE=(
  SKILL.md README.md
  bootstrap.sh requirements.txt pyproject.toml pytest.ini metrics.json
  scripts references rules schemas tests eval docs samples benchmarks database .github
)

for item in "${INCLUDE[@]}"; do
  [[ -e "$ROOT/$item" ]] || continue
  if [[ -d "$ROOT/$item" ]]; then
    rsync -a \
      --exclude '*.pyc' --exclude '__pycache__/' \
      --exclude '.DS_Store' --exclude 'Thumbs.db' \
      --exclude '_backup_*/' --exclude 'erp_token.txt' --exclude '.venv/' \
      "$ROOT/$item" "$STAGE/"
  else
    rsync -a "$ROOT/$item" "$STAGE/"
  fi
done

# 硬闸：暂存区绝不允许出现凭证/运行期数据，出现即中止
echo "--- 暂存区自检 ---"
LEAK=0
for pat in '\.env$' 'erp_token\.txt$' '\.sqlite3?$' '^\./logs/'; do
  HITS="$(find "$STAGE" -type f | grep -E "$pat" || true)"
  if [[ -n "$HITS" ]]; then
    echo "FAIL: 暂存区发现禁止文件 pattern=${pat}" >&2
    echo "$HITS" >&2
    LEAK=1
  fi
done
[[ $LEAK -eq 0 ]] || exit 1
echo "文件数: $(find "$STAGE" -type f | wc -l | tr -d ' ')  体积: $(du -sh "$STAGE" | cut -f1)"
echo "密钥扫描: $(grep -rlE 'eyJ[A-Za-z0-9_-]{20,}\.' "$STAGE" 2>/dev/null | wc -l | tr -d ' ') 个文件命中 JWT 字面量"
echo "-------------------"

skillhub publish "$STAGE" "$@"

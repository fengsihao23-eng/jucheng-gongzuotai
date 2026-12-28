#!/usr/bin/env bash
# 聚成工作台历史 Docker 镜像与悬空构建缓存安全清理脚本（U24）
#
# 清理目标：
#   1. 已废弃的旧实验镜像：jucheng-xiaoju-review* / jucheng-xiaoju-studio* / jucheng-office-actions*
#   2. 超出最近 KEEP_ROLLBACKS（默认 3）个的 jucheng-api-rollback 与 deploy-api 历史镜像
#   3. 悬空镜像（<none>:<none>）与悬空构建缓存（builder prune）
#
# 安全铁律（绝不误删）：
#   - 绝不删除任何当前运行中或已创建容器所依赖的镜像 ID；
#   - 绝不删除 postgres / nginx / wecom-picker / 当前 office-preview / 当前 xiaoju-workspace 镜像；
#   - 支持 --dry-run 预演模式，精确输出将被清理的镜像明细与释放磁盘空间。
set -euo pipefail

DEPLOY_DIR="${DEPLOY_DIR:-/opt/jucheng/deploy}"
KEEP_ROLLBACKS="${KEEP_ROLLBACKS:-3}"
DRY_RUN=0
PRUNE_BUILD_CACHE=1
COMPOSE_FILE="${COMPOSE_FILE:-${DEPLOY_DIR}/docker-compose.yml}"

usage() {
  cat <<'EOF'
用法：
  prune-images.sh [选项]

选项：
  --dry-run                  预演模式：仅列出将被删除的镜像及精确释放空间，不执行任何删除
  --keep-rollbacks <数量>    保留最近的 jucheng-api-rollback / deploy-api 镜像数量（默认: 3）
  --compose-file <路径>      指定 docker-compose.yml 以自动保护现役镜像标签
  --no-build-cache           不清理 Docker 构建缓存
  -h, --help                 显示本帮助信息
EOF
}

log_info() { printf '[prune-images %s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"; }
log_warn() { printf '[prune-images %s] [WARN] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >&2; }
log_err()  { printf '[prune-images %s] [ERROR] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >&2; }

format_bytes() {
  local bytes="${1:-0}"
  awk -v b="$bytes" 'BEGIN {
    if (b >= 1073741824) printf "%.2f GB (%d bytes)", b / 1073741824, b;
    else if (b >= 1048576) printf "%.2f MB (%d bytes)", b / 1048576, b;
    else if (b >= 1024) printf "%.2f KB (%d bytes)", b / 1024, b;
    else printf "%d B", b;
  }'
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --keep-rollbacks)
      KEEP_ROLLBACKS="${2:?缺少保留数量}"
      if [[ ! "$KEEP_ROLLBACKS" =~ ^[0-9]+$ ]] || (( KEEP_ROLLBACKS < 1 )); then
        log_err "--keep-rollbacks 须为正整数"
        exit 2
      fi
      shift 2
      ;;
    --compose-file)
      COMPOSE_FILE="${2:?缺少 compose 文件路径}"
      shift 2
      ;;
    --no-build-cache)
      PRUNE_BUILD_CACHE=0
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      log_err "未知参数: $1"
      usage
      exit 2
      ;;
  esac
done

if ! command -v docker >/dev/null 2>&1; then
  log_err "未找到 docker 命令"
  exit 1
fi

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

PROTECTED_IDS_FILE="$TMP_DIR/protected_ids.txt"
PROTECTED_REFS_FILE="$TMP_DIR/protected_refs.txt"
CANDIDATE_REFS_FILE="$TMP_DIR/candidate_refs.txt"
: > "$PROTECTED_IDS_FILE"
: > "$PROTECTED_REFS_FILE"
: > "$CANDIDATE_REFS_FILE"

add_protected_id() {
  local img_id="$1"
  if [[ -n "$img_id" ]]; then
    printf '%s\n' "$img_id" >> "$PROTECTED_IDS_FILE"
  fi
}

add_protected_ref() {
  local ref="$1"
  [[ -z "$ref" ]] && return 0
  printf '%s\n' "$ref" >> "$PROTECTED_REFS_FILE"
  local resolved
  resolved="$(docker image inspect --format '{{.Id}}' "$ref" 2>/dev/null || true)"
  if [[ -n "$resolved" ]]; then
    add_protected_id "$resolved"
  fi
  return 0
}

is_protected_repo_ref() {
  local ref="$1"
  local repo="${ref%%:*}"
  # 铁律：永远保护基础服务、wecom-picker、office-preview、xiaoju-workspace
  case "$repo" in
    postgres|*/postgres|nginx|*/nginx|*wecom-picker*|*office-preview*|*xiaoju-workspace*)
      return 0
      ;;
  esac
  if grep -Fxq "$ref" "$PROTECTED_REFS_FILE" 2>/dev/null; then
    return 0
  fi
  return 1
}

is_protected_image_id() {
  local img_id="$1"
  grep -Fxq "$img_id" "$PROTECTED_IDS_FILE" 2>/dev/null
}

# 1. 收集所有容器（运行中 + 已停止）依赖的镜像 ID
log_info "正在扫描所有运行中与存量容器依赖的受保护镜像..."
while IFS= read -r cid; do
  [[ -z "$cid" ]] && continue
  img_id="$(docker inspect --format '{{.Image}}' "$cid" 2>/dev/null || true)"
  img_ref="$(docker inspect --format '{{.Config.Image}}' "$cid" 2>/dev/null || true)"
  add_protected_id "$img_id"
  add_protected_ref "$img_ref"
done < <(docker ps -aq 2>/dev/null || true)

# 2. 扫描 docker-compose.yml 中声明的现役基础与工具镜像（office-preview / xiaoju-workspace / postgres / nginx 等）
if [[ -f "$COMPOSE_FILE" ]]; then
  while IFS= read -r img_line; do
    [[ -n "$img_line" ]] && add_protected_ref "$img_line"
  done < <(awk '/^[[:space:]]*image:[[:space:]]*/ { sub(/^[[:space:]]*image:[[:space:]]*/, ""); gsub(/["'\''[:space:]]/, ""); print }' "$COMPOSE_FILE")
fi

# 3. 额外强制保护宿主机上所有 postgres / nginx / wecom-picker / office-preview / xiaoju-workspace 镜像 ID
while IFS=$'\t' read -r full_id repo tag; do
  [[ -z "$full_id" ]] && continue
  ref="${repo}:${tag}"
  if is_protected_repo_ref "$ref"; then
    add_protected_id "$full_id"
    printf '%s\n' "$ref" >> "$PROTECTED_REFS_FILE"
  fi
done < <(docker images --no-trunc --format '{{.ID}}\t{{.Repository}}\t{{.Tag}}' 2>/dev/null || true)

sort -u -o "$PROTECTED_IDS_FILE" "$PROTECTED_IDS_FILE"
sort -u -o "$PROTECTED_REFS_FILE" "$PROTECTED_REFS_FILE"
log_info "已锁定受保护镜像 ID 共 $(wc -l < "$PROTECTED_IDS_FILE" | tr -d ' ') 个"

# 4. 收集废弃实验镜像：jucheng-xiaoju-review* / jucheng-xiaoju-studio* / jucheng-office-actions*
while IFS=$'\t' read -r full_id repo tag created; do
  [[ -z "$full_id" ]] && continue
  ref="${repo}:${tag}"
  case "$repo" in
    jucheng-xiaoju-review*|jucheng-xiaoju-studio*|jucheng-office-actions*)
      if ! is_protected_image_id "$full_id" && ! is_protected_repo_ref "$ref"; then
        printf '%s\t%s\t%s\t%s\n' "$full_id" "$ref" "$created" "废弃历史镜像" >> "$CANDIDATE_REFS_FILE"
      fi
      ;;
  esac
done < <(docker images --no-trunc --format '{{.ID}}\t{{.Repository}}\t{{.Tag}}\t{{.CreatedAt}}' 2>/dev/null || true)

# 5. 收集超过 KEEP_ROLLBACKS 个的 jucheng-api-rollback 与 deploy-api 历史镜像
collect_excess_repo() {
  local target_repo="$1"
  local rows_file="$TMP_DIR/repo_${target_repo}.txt"
  : > "$rows_file"
  while IFS=$'\t' read -r full_id repo tag created; do
    [[ "$repo" != "$target_repo" ]] && continue
    [[ "$tag" == "<none>" ]] && continue
    local epoch
    epoch="$(docker image inspect --format '{{.Created}}' "$full_id" 2>/dev/null || printf '%s' "$created")"
    printf '%s\t%s\t%s:%s\n' "$epoch" "$full_id" "$repo" "$tag" >> "$rows_file"
  done < <(docker images --no-trunc --format '{{.ID}}\t{{.Repository}}\t{{.Tag}}\t{{.CreatedAt}}' 2>/dev/null || true)

  if [[ ! -s "$rows_file" ]]; then
    return 0
  fi

  local idx=0
  while IFS=$'\t' read -r created full_id ref; do
    idx=$((idx + 1))
    if (( idx <= KEEP_ROLLBACKS )); then
      log_info "保留最新回滚镜像 (${idx}/${KEEP_ROLLBACKS}): ${ref}"
      continue
    fi
    if is_protected_image_id "$full_id" || is_protected_repo_ref "$ref"; then
      log_info "跳过受保护镜像（容器正在使用）: ${ref}"
      continue
    fi
    printf '%s\t%s\t%s\t%s\n' "$full_id" "$ref" "$created" "超出保留数(${KEEP_ROLLBACKS})" >> "$CANDIDATE_REFS_FILE"
  done < <(sort -r "$rows_file")
}

collect_excess_repo "jucheng-api-rollback"
collect_excess_repo "deploy-api"

# 6. 收集未受保护的悬空镜像 (<none>:<none>)
while IFS=$'\t' read -r full_id created; do
  [[ -z "$full_id" ]] && continue
  if ! is_protected_image_id "$full_id"; then
    printf '%s\t%s\t%s\t%s\n' "$full_id" "$full_id" "$created" "悬空镜像(<none>)" >> "$CANDIDATE_REFS_FILE"
  fi
done < <(docker images --no-trunc --filter "dangling=true" --format '{{.ID}}\t{{.CreatedAt}}' 2>/dev/null || true)

# 7. 计算待清理镜像精确磁盘空间（按唯一 Image ID 去重统计，避免同 ID 多 tag 重复计数）
UNIQUE_IDS_FILE="$TMP_DIR/unique_candidate_ids.txt"
: > "$UNIQUE_IDS_FILE"
TOTAL_IMAGE_BYTES=0
CANDIDATE_COUNT=0

if [[ -s "$CANDIDATE_REFS_FILE" ]]; then
  printf '\n%-48s %-14s %-16s %s\n' "镜像引用/ID" "大小" "原因" "创建时间"
  printf '%s\n' "----------------------------------------------------------------------------------------------------"
  while IFS=$'\t' read -r full_id ref created reason; do
    CANDIDATE_COUNT=$((CANDIDATE_COUNT + 1))
    size_bytes="$(docker image inspect --format '{{.Size}}' "$full_id" 2>/dev/null || echo 0)"
    if ! grep -Fxq "$full_id" "$UNIQUE_IDS_FILE" 2>/dev/null; then
      printf '%s\n' "$full_id" >> "$UNIQUE_IDS_FILE"
      TOTAL_IMAGE_BYTES=$((TOTAL_IMAGE_BYTES + size_bytes))
    fi
    size_human="$(format_bytes "$size_bytes")"
    printf '%-48s %-14s %-16s %s\n' "${ref:0:48}" "${size_human%% (*}" "$reason" "$created"
  done < "$CANDIDATE_REFS_FILE"
  printf '\n'
fi

# 估算悬空构建缓存可回收空间
BUILD_CACHE_RECLAIMABLE="0B"
if (( PRUNE_BUILD_CACHE == 1 )); then
  BUILD_CACHE_RECLAIMABLE="$(docker system df --format '{{.Type}}\t{{.Reclaimable}}' 2>/dev/null | awk -F'\t' '$1=="Build Cache" { print $2 }' | head -n 1 || echo "0B")"
  [[ -z "$BUILD_CACHE_RECLAIMABLE" ]] && BUILD_CACHE_RECLAIMABLE="0B"
fi

log_info "待清理镜像条目: ${CANDIDATE_COUNT} 个（去重镜像 ID: $(wc -l < "$UNIQUE_IDS_FILE" | tr -d ' ') 个）"
log_info "镜像预计释放磁盘空间: $(format_bytes "$TOTAL_IMAGE_BYTES")"
if (( PRUNE_BUILD_CACHE == 1 )); then
  log_info "Docker 构建缓存预计可回收空间: ${BUILD_CACHE_RECLAIMABLE}"
fi

if (( DRY_RUN == 1 )); then
  log_info "[DRY-RUN] 预演模式结束，未执行任何删除操作。"
  exit 0
fi

# 8. 执行安全清理（每条删除前再次核对不在受保护列表中，不使用 --force 强删正在使用的镜像）
REMOVED=0
FAILED=0
if [[ -s "$CANDIDATE_REFS_FILE" ]]; then
  while IFS=$'\t' read -r full_id ref _created _reason; do
    if is_protected_image_id "$full_id"; then
      log_warn "二次安全校验拦截受保护镜像: $ref"
      continue
    fi
    if docker rmi "$ref" >/dev/null 2>&1; then
      REMOVED=$((REMOVED + 1))
      log_info "已删除镜像: $ref"
    else
      FAILED=$((FAILED + 1))
      log_warn "跳过无法删除的镜像（可能被其他标签/子层依赖）: $ref"
    fi
  done < "$CANDIDATE_REFS_FILE"
fi

if (( PRUNE_BUILD_CACHE == 1 )); then
  log_info "正在清理未使用/悬空构建缓存..."
  docker builder prune -f --filter "until=24h" || log_warn "构建缓存清理返回非零状态"
fi

log_info "清理完成：成功删除 ${REMOVED} 个镜像引用，跳过 ${FAILED} 个，镜像释放约 $(format_bytes "$TOTAL_IMAGE_BYTES")。"
docker system df || true

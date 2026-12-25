#!/usr/bin/env bash
# 聚成工作台完整备份与校验脚本（U24）
#
# 备份范围（5 大核心资产）：
#   1. PostgreSQL 逻辑归档（pg_dump -Fc）+ pg_restore --list 结构验证
#   2. 上传文件卷（api 容器 /data/files）
#   3. 小聚工作区卷（Docker volume: jucheng_xiaoju_workspaces）
#   4. 小聚会话与任务持久化目录（api 容器 /data/xiaoju，含 sessions/ 与 tasks/）
#   5. 脱敏后的接入配置元数据（docker-compose.yml / nginx.conf / 脱敏 .env / 脱敏 integrations.json；
#      可选 --encrypt-passphrase-file 以 0600 权限 AES-256-CBC+PBKDF2 加密打包原始配置）
#
# 产物包含 SHA256SUMS 校验清单与 MANIFEST.json，支持 --verify 独立验真与 7 天滚动清理。
set -euo pipefail
umask 077

DEPLOY_DIR="${DEPLOY_DIR:-/opt/jucheng/deploy}"
APP_ROOT="${APP_ROOT:-$(dirname "$DEPLOY_DIR")}"
BACKUP_ROOT="${BACKUP_ROOT:-${DEPLOY_DIR}/backups/full}"
RETENTION_DAYS="${RETENTION_DAYS:-7}"
PG_USER="${PG_USER:-jucheng}"
PG_DB="${PG_DB:-jucheng}"
WORKSPACE_VOLUME="${WORKSPACE_VOLUME:-jucheng_xiaoju_workspaces}"
ENCRYPT_PASSPHRASE_FILE="${ENCRYPT_PASSPHRASE_FILE:-}"
VERIFY_TARGET=""

usage() {
  cat <<'EOF'
用法：
  backup-full.sh [选项]

选项：
  --verify <目录>                     校验指定备份目录的 SHA256SUMS、pg_dump 结构、tar 完整性与脱敏检查
  --backup-root <目录>                备份根目录（默认: /opt/jucheng/deploy/backups/full）
  --deploy-dir <目录>                 部署目录（默认: /opt/jucheng/deploy）
  --retention-days <天数>             保留最近 N 天备份并自动滚动清理（默认: 7）
  --encrypt-passphrase-file <文件>    可选：使用 AES-256-CBC+PBKDF2 加密打包配置元数据（文件权限须为 0600）
  -h, --help                          显示本帮助信息
EOF
}

log_info() { printf '[backup-full %s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"; }
log_warn() { printf '[backup-full %s] [WARN] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >&2; }
log_err()  { printf '[backup-full %s] [ERROR] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >&2; }

sha256_file() {
  local target="$1"
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$target"
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$target"
  else
    log_err "未找到 sha256sum 或 shasum 命令"
    return 1
  fi
}

sha256_check_file() {
  local sums_file="$1"
  local dir
  dir="$(dirname "$sums_file")"
  (
    cd "$dir"
    if command -v sha256sum >/dev/null 2>&1; then
      sha256sum -c "$(basename "$sums_file")"
    elif command -v shasum >/dev/null 2>&1; then
      shasum -a 256 -c "$(basename "$sums_file")"
    else
      log_err "未找到 sha256sum 或 shasum 命令"
      return 1
    fi
  )
}

redact_env_file() {
  local src="$1"
  local dst="$2"
  # 自动脱敏所有敏感键明文，保留配置键名与非敏感运行参数用于灾备比对
  awk '
    /^[[:space:]]*#/ || /^[[:space:]]*$/ { print; next }
    {
      idx = index($0, "=")
      if (idx == 0) { print; next }
      key = substr($0, 1, idx - 1)
      val = substr($0, idx + 1)
      upper = toupper(key)
      if (upper ~ /(PASSWORD|PASSWD|SECRET|TOKEN|API_KEY|AES_KEY|PRIVATE_KEY|WEBHOOK|CREDENTIAL|SIGNING|CIPHER|DATABASE_URL)/) {
        if (val == "") {
          print key "="
        } else {
          print key "=***REDACTED***"
        }
      } else {
        print $0
      }
    }
  ' "$src" > "$dst"
  chmod 0600 "$dst"
}

redact_json_stream() {
  local dst="$1"
  if command -v python3 >/dev/null 2>&1; then
    python3 -c '
import json, re, sys
SENSITIVE = re.compile(r"(password|passwd|secret|token|key|aes|credential|webhook|cipher|private)", re.I)
def walk(v):
    if isinstance(v, dict):
        return {k: ("***REDACTED***" if (SENSITIVE.search(str(k)) and val not in ("", None)) else walk(val)) for k, val in v.items()}
    if isinstance(v, list):
        return [walk(x) for x in v]
    return v
raw = sys.stdin.read().strip()
if not raw:
    print("{}")
else:
    data = json.loads(raw)
    print(json.dumps(walk(data), ensure_ascii=False, indent=2, sort_keys=True))
' > "$dst"
  else
    # 无 python3 时做保守全值脱敏，确保绝不落盘任何密钥明文
    sed -E 's/("[^"]*(secret|token|key|password|aes|webhook|credential)[^"]*"[[:space:]]*:[[:space:]]*)"[^"]*"/\1"***REDACTED***"/gi' > "$dst"
  fi
  chmod 0600 "$dst"
}

verify_backup() {
  local target_dir="$1"
  if [[ ! -d "$target_dir" ]]; then
    log_err "备份目录不存在: $target_dir"
    return 1
  fi
  log_info "开始校验备份目录: $target_dir"

  local sums_file="$target_dir/SHA256SUMS"
  if [[ ! -s "$sums_file" ]]; then
    log_err "缺少有效的 SHA256SUMS 清单: $sums_file"
    return 1
  fi
  sha256_check_file "$sums_file"
  log_info "SHA256SUMS 全部校验通过"

  local required=(
    "database.dump"
    "files.tar.gz"
    "xiaoju-workspaces.tar.gz"
    "xiaoju-state.tar.gz"
    "config-metadata-redacted.tar.gz"
  )
  local item
  for item in "${required[@]}"; do
    if [[ ! -s "$target_dir/$item" ]]; then
      log_err "缺失或空备份产物: $item"
      return 1
    fi
  done

  # 校验 tar.gz 压缩包目录结构完整性
  local archive
  for archive in files.tar.gz xiaoju-workspaces.tar.gz xiaoju-state.tar.gz config-metadata-redacted.tar.gz; do
    tar -tzf "$target_dir/$archive" >/dev/null
    log_info "归档完整性校验通过: $archive"
  done

  # 校验 PostgreSQL custom dump 结构（优先使用本地 pg_restore，否则通过 compose db 容器校验）
  if command -v pg_restore >/dev/null 2>&1; then
    pg_restore --list "$target_dir/database.dump" >/dev/null
    log_info "PostgreSQL 归档校验通过（本机 pg_restore）"
  elif [[ -f "$DEPLOY_DIR/docker-compose.yml" ]] && command -v docker >/dev/null 2>&1; then
    (cd "$DEPLOY_DIR" && docker compose exec -T db pg_restore --list < "$target_dir/database.dump" >/dev/null)
    log_info "PostgreSQL 归档校验通过（db 容器 pg_restore）"
  else
    # 至少核验 PostgreSQL custom format 魔数 PGDMP
    local magic
    magic="$(head -c 5 "$target_dir/database.dump" || true)"
    if [[ "$magic" != "PGDMP" ]]; then
      log_err "database.dump 头部魔数无效（期望 PGDMP）"
      return 1
    fi
    log_info "PostgreSQL 归档魔数校验通过（PGDMP）"
  fi

  # 确认脱敏配置包未混入常见明文密钥片段
  local tmp_check
  tmp_check="$(mktemp -d)"
  trap 'rm -rf "$tmp_check"' RETURN
  tar -xzf "$target_dir/config-metadata-redacted.tar.gz" -C "$tmp_check"
  if grep -rnE '(^|[[:space:]])(DB_PASSWORD|SECRET_KEY|LLM_API_KEY|WECOM_SECRET|WECOM_CALLBACK_AES_KEY|LEMONCLOUD_APP_SECRET)=([^[:space:]\*]|(\*[^\*]))' "$tmp_check" >/dev/null 2>&1; then
    log_err "脱敏配置包校验失败：检测到疑似未脱敏密钥明文！"
    return 1
  fi
  log_info "脱敏配置包安全检查通过（未检测到密钥明文）"
  log_info "备份验证全部通过: $target_dir"
}

prune_old_backups() {
  local keep_days="$1"
  if [[ ! -d "$BACKUP_ROOT" ]]; then
    return 0
  fi
  # 按时间倒序列出全部 full-* 目录，始终至少保留最新 1 份成功备份防止误清空
  local dirs=()
  while IFS= read -r d; do
    [[ -n "$d" ]] && dirs+=("$d")
  done < <(find "$BACKUP_ROOT" -mindepth 1 -maxdepth 1 -type d -name 'full-*' | sort -r)

  if (( ${#dirs[@]} <= 1 )); then
    log_info "历史备份数量 <= 1，跳过滚动清理"
    return 0
  fi

  local deleted=0
  local candidate
  while IFS= read -r candidate; do
    [[ -z "$candidate" ]] && continue
    if [[ "$candidate" == "${dirs[0]}" ]]; then
      continue
    fi
    rm -rf "$candidate"
    deleted=$((deleted + 1))
    log_info "已清理超过 ${keep_days} 天的历史备份: $candidate"
  done < <(find "$BACKUP_ROOT" -mindepth 1 -maxdepth 1 -type d -name 'full-*' -mtime "+${keep_days}")

  log_info "滚动清理完成：共清理 ${deleted} 份历史备份（保留最近 ${keep_days} 天）"
}

backup_workspace_volume() {
  local output_tar="$1"
  # 优先从正在运行的 api 容器的 /workspaces 目录只读打包，避免拉取外部镜像；若失败回退到独立卷挂载
  if docker compose exec -T api sh -c 'test -d /workspaces' </dev/null 2>/dev/null; then
    docker compose exec -T api tar -czf - -C /workspaces . </dev/null > "$output_tar"
    return 0
  fi
  if docker volume inspect "$WORKSPACE_VOLUME" >/dev/null 2>&1; then
    local helper_image
    helper_image="$(docker compose images -q api | head -n 1 || true)"
    if [[ -n "$helper_image" ]]; then
      docker run --rm -v "${WORKSPACE_VOLUME}:/src:ro" "$helper_image" tar -czf - -C /src . > "$output_tar"
      return 0
    fi
  fi
  log_warn "未检测到可用的小聚工作区卷，生成空占位归档"
  local empty_dir
  empty_dir="$(mktemp -d)"
  printf 'empty-workspace-snapshot\n' > "$empty_dir/.backup-placeholder"
  tar -czf "$output_tar" -C "$empty_dir" .
  rm -rf "$empty_dir"
}

run_backup() {
  if [[ ! -f "$DEPLOY_DIR/docker-compose.yml" ]]; then
    log_err "未找到部署编排文件: $DEPLOY_DIR/docker-compose.yml"
    exit 1
  fi
  cd "$DEPLOY_DIR"

  local stamp target_dir tmp_meta
  stamp="$(date '+%Y%m%d-%H%M%S')"
  target_dir="${BACKUP_ROOT}/full-${stamp}"
  mkdir -p "$target_dir"
  chmod 0700 "$target_dir"

  log_info "开始执行聚成工作台完整备份 -> $target_dir"

  # 1. PostgreSQL pg_dump -Fc
  log_info "[1/5] 备份 PostgreSQL 数据库 (${PG_DB})..."
  docker compose exec -T db pg_dump -U "$PG_USER" -Fc "$PG_DB" </dev/null > "$target_dir/database.dump"
  test -s "$target_dir/database.dump"
  docker compose exec -T db pg_restore --list < "$target_dir/database.dump" > "$target_dir/database.contents"
  chmod 0600 "$target_dir/database.dump" "$target_dir/database.contents"

  # 2. /data/files 上传文件卷
  log_info "[2/5] 备份上传文件卷 (/data/files)..."
  docker compose exec -T api sh -c 'mkdir -p /data/files && tar -czf - -C /data files' </dev/null > "$target_dir/files.tar.gz"
  chmod 0600 "$target_dir/files.tar.gz"

  # 3. jucheng_xiaoju_workspaces 小聚工作区卷
  log_info "[3/5] 备份小聚工作区卷 (${WORKSPACE_VOLUME})..."
  backup_workspace_volume "$target_dir/xiaoju-workspaces.tar.gz"
  chmod 0600 "$target_dir/xiaoju-workspaces.tar.gz"

  # 4. 小聚会话与任务持久化目录 (/data/xiaoju: sessions/ + tasks/)
  log_info "[4/5] 备份小聚会话与任务持久化目录 (/data/xiaoju)..."
  docker compose exec -T api sh -c 'mkdir -p /data/xiaoju/sessions /data/xiaoju/tasks && tar -czf - -C /data xiaoju' </dev/null > "$target_dir/xiaoju-state.tar.gz"
  chmod 0600 "$target_dir/xiaoju-state.tar.gz"

  # 5. 脱敏后的接入配置元数据（权限严格 0600）
  log_info "[5/5] 备份脱敏接入配置元数据..."
  tmp_meta="$(mktemp -d)"
  trap 'rm -rf "$tmp_meta"' EXIT
  chmod 0700 "$tmp_meta"
  mkdir -p "$tmp_meta/redacted" "$tmp_meta/raw"

  [[ -f "$DEPLOY_DIR/docker-compose.yml" ]] && cp "$DEPLOY_DIR/docker-compose.yml" "$tmp_meta/redacted/docker-compose.yml"
  [[ -f "$DEPLOY_DIR/nginx.conf" ]] && cp "$DEPLOY_DIR/nginx.conf" "$tmp_meta/redacted/nginx.conf"
  if [[ -f "$DEPLOY_DIR/.env" ]]; then
    redact_env_file "$DEPLOY_DIR/.env" "$tmp_meta/redacted/deploy.env.redacted"
    cp "$DEPLOY_DIR/.env" "$tmp_meta/raw/deploy.env"
  fi
  if [[ -f "$APP_ROOT/backend/.env" ]]; then
    redact_env_file "$APP_ROOT/backend/.env" "$tmp_meta/redacted/backend.env.redacted"
    cp "$APP_ROOT/backend/.env" "$tmp_meta/raw/backend.env"
  fi
  if docker compose exec -T api sh -c 'test -f /data/integrations.json' </dev/null 2>/dev/null; then
    docker compose exec -T api cat /data/integrations.json </dev/null > "$tmp_meta/raw/integrations.json"
    redact_json_stream "$tmp_meta/redacted/integrations.json.redacted" < "$tmp_meta/raw/integrations.json"
  else
    printf '{}\n' > "$tmp_meta/redacted/integrations.json.redacted"
  fi

  tar -czf "$target_dir/config-metadata-redacted.tar.gz" -C "$tmp_meta/redacted" .
  chmod 0600 "$target_dir/config-metadata-redacted.tar.gz"

  # 若显式指定加密口令文件，则将原始配置以 AES-256-CBC + PBKDF2 加密归档（0600 权限）
  if [[ -n "$ENCRYPT_PASSPHRASE_FILE" ]]; then
    if [[ ! -r "$ENCRYPT_PASSPHRASE_FILE" ]]; then
      log_err "加密口令文件不可读: $ENCRYPT_PASSPHRASE_FILE"
      exit 1
    fi
    tar -czf - -C "$tmp_meta/raw" . | openssl enc -aes-256-cbc -pbkdf2 -salt \
      -pass "file:${ENCRYPT_PASSPHRASE_FILE}" -out "$target_dir/config-secrets.tar.gz.enc"
    chmod 0600 "$target_dir/config-secrets.tar.gz.enc"
    log_info "已生成加密配置归档: config-secrets.tar.gz.enc（权限 0600）"
  fi

  rm -rf "$tmp_meta"
  trap - EXIT

  # 写入 MANIFEST.json 元数据清单
  local app_rev
  app_rev="$(docker compose exec -T api python -c 'from app.core.config import settings; print(settings.app_revision or "")' </dev/null 2>/dev/null || true)"
  cat > "$target_dir/MANIFEST.json" <<EOF
{
  "backup_id": "full-${stamp}",
  "created_at": "$(date -u '+%Y-%m-%dT%H:%M:%SZ')",
  "host": "$(hostname)",
  "app_revision": "${app_rev}",
  "pg_db": "${PG_DB}",
  "workspace_volume": "${WORKSPACE_VOLUME}",
  "retention_days": ${RETENTION_DAYS},
  "encrypted_secrets": $( [[ -f "$target_dir/config-secrets.tar.gz.enc" ]] && echo "true" || echo "false" )
}
EOF
  chmod 0600 "$target_dir/MANIFEST.json"

  # 生成 SHA256SUMS 校验清单
  (
    cd "$target_dir"
    : > SHA256SUMS
    local f
    for f in database.dump database.contents files.tar.gz xiaoju-workspaces.tar.gz xiaoju-state.tar.gz config-metadata-redacted.tar.gz config-secrets.tar.gz.enc MANIFEST.json; do
      if [[ -f "$f" ]]; then
        sha256_file "$f" >> SHA256SUMS
      fi
    done
    chmod 0600 SHA256SUMS
  )

  # 备份完成后立即执行完整自检
  verify_backup "$target_dir"

  # 滚动清理过期历史备份
  prune_old_backups "$RETENTION_DAYS"

  log_info "全部备份任务成功完成: $target_dir"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --verify)
      VERIFY_TARGET="${2:?缺少待校验备份目录}"
      shift 2
      ;;
    --backup-root)
      BACKUP_ROOT="${2:?缺少备份根目录}"
      shift 2
      ;;
    --deploy-dir)
      DEPLOY_DIR="${2:?缺少部署目录}"
      APP_ROOT="$(dirname "$DEPLOY_DIR")"
      shift 2
      ;;
    --retention-days)
      RETENTION_DAYS="${2:?缺少保留天数}"
      if [[ ! "$RETENTION_DAYS" =~ ^[0-9]+$ ]] || (( RETENTION_DAYS < 1 )); then
        log_err "--retention-days 须为正整数"
        exit 2
      fi
      shift 2
      ;;
    --encrypt-passphrase-file)
      ENCRYPT_PASSPHRASE_FILE="${2:?缺少加密口令文件路径}"
      shift 2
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

if [[ -n "$VERIFY_TARGET" ]]; then
  verify_backup "$VERIFY_TARGET"
else
  run_backup
fi

#!/usr/bin/env bash
# 为通用工作区准备独立执行用户。只在 Linux 服务器上以 root 运行；重复执行安全。
#
# 用法：
#   sudo bash scripts/setup_workspace_runner.sh
#   sudo bash scripts/setup_workspace_runner.sh maodou maodou-workspace \
#        /var/lib/maodou-workspace /opt/maodou
#
# 做的事：
#   1. 创建 maodou-workspace 系统用户（如果不存在）
#   2. 工作区目录 /var/lib/maodou-workspace 归它所有，并且 maodou 通过附加组可读写
#   3. 给 maodou 一条 sudo 规则：只能以 maodou-workspace 身份运行 /bin/bash
#   4. 收紧 .env / .env.bak*、data、backups、logs 的权限，避免执行用户读到密钥和数据
#   5. 实测 maodou-workspace 读不到 .env，并能写入工作区

set -euo pipefail

SERVICE_USER="${1:-maodou}"
RUNNER_USER="${2:-maodou-workspace}"
WORKSPACE_ROOT="${3:-/var/lib/maodou-workspace}"
PROJECT_DIR="${4:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
SUDOERS_FILE="/etc/sudoers.d/maodou-workspace"

if [ "$(id -u)" -ne 0 ]; then
  echo "必须用 root 运行：sudo bash $0" >&2
  exit 1
fi
for account in "$SERVICE_USER" "$RUNNER_USER"; do
  if ! [[ "$account" =~ ^[a-z_][a-z0-9_-]*$ ]]; then
    echo "账号名不合法：$account" >&2
    exit 1
  fi
done
if ! id -u "$SERVICE_USER" >/dev/null 2>&1; then
  echo "找不到机器人系统用户：$SERVICE_USER" >&2
  exit 1
fi
case "$WORKSPACE_ROOT" in
  /*) ;;
  *)
    echo "工作区根目录必须是绝对路径：$WORKSPACE_ROOT" >&2
    exit 1
    ;;
esac

PROJECT_REAL="$(readlink -f "$PROJECT_DIR")"
WORKSPACE_REAL="$(readlink -m "$WORKSPACE_ROOT")"
if [ "$WORKSPACE_REAL" = "/" ] || [ -z "$WORKSPACE_REAL" ]; then
  echo "不能把工作区设成根目录" >&2
  exit 1
fi
case "$WORKSPACE_REAL/" in
  "$PROJECT_REAL/"*)
    echo "工作区不能放在项目代码目录里：$WORKSPACE_REAL" >&2
    exit 1
    ;;
esac

if ! id -u "$RUNNER_USER" >/dev/null 2>&1; then
  useradd --system --user-group --home-dir "$WORKSPACE_ROOT" \
    --no-create-home --shell /usr/sbin/nologin "$RUNNER_USER"
  echo "已创建执行用户：$RUNNER_USER"
fi

install -d -m 2770 -o "$RUNNER_USER" -g "$RUNNER_USER" "$WORKSPACE_ROOT"
chown -R "$RUNNER_USER:$RUNNER_USER" "$WORKSPACE_ROOT"
chmod 2770 "$WORKSPACE_ROOT"

# 机器人用户通过附加组读写工作区；文件由 bot 创建时目录的 setgid 会让组沿用。
if ! id -nG "$SERVICE_USER" | tr ' ' '\n' | grep -qx "$RUNNER_USER"; then
  usermod -aG "$RUNNER_USER" "$SERVICE_USER"
fi

# 隐藏密钥与聊天数据。只处理根目录下的 .env 及历史备份；.env.example 也收紧无妨。
while IFS= read -r -d '' env_file; do
  chown "$SERVICE_USER" "$env_file"
  chmod 600 "$env_file"
done < <(find "$PROJECT_REAL" -maxdepth 1 -type f -name '.env*' -print0)
for private_dir in "$PROJECT_REAL/data" "$PROJECT_REAL/backups" "$PROJECT_REAL/logs"; do
  if [ -d "$private_dir" ]; then
    chown "$SERVICE_USER" "$private_dir"
    chmod 700 "$private_dir"
  fi
done

TMP_SUDO="$(mktemp)"
trap 'rm -f "$TMP_SUDO"' EXIT
cat > "$TMP_SUDO" <<EOF
# Managed by scripts/setup_workspace_runner.sh.
# 允许机器人用户（只能）以工作区执行用户的身份启动固定解释器，命令从 stdin 传入。
Defaults:${SERVICE_USER} !requiretty
${SERVICE_USER} ALL=(${RUNNER_USER}) NOPASSWD: /bin/bash
EOF
visudo -cf "$TMP_SUDO" >/dev/null
install -m 0440 -o root -g root "$TMP_SUDO" "$SUDOERS_FILE"
visudo -cf "$SUDOERS_FILE" >/dev/null

# 确认隔离真的生效：执行用户不能读 .env，也不能穿过 data 目录。
if [ -f "$PROJECT_REAL/.env" ] && \
   runuser -u "$RUNNER_USER" -- test -r "$PROJECT_REAL/.env"; then
  echo "隔离检查失败：$RUNNER_USER 仍然能读取 $PROJECT_REAL/.env" >&2
  exit 1
fi
if [ -f "$PROJECT_REAL/data/maodou.sqlite3" ] && \
   runuser -u "$RUNNER_USER" -- test -r "$PROJECT_REAL/data/maodou.sqlite3"; then
  echo "隔离检查失败：$RUNNER_USER 仍然能读取数据库；请确认 data 目录权限为 700" >&2
  exit 1
fi

TARGET_Q="$(printf '%q' "$WORKSPACE_ROOT")"
if ! runuser -u "$SERVICE_USER" -- sudo -n -u "$RUNNER_USER" -- \
     /bin/bash -c "test -w $TARGET_Q"; then
  echo "隔离检查失败：$SERVICE_USER 不能通过 sudo 以 $RUNNER_USER 写工作区" >&2
  exit 1
fi

echo "工作区执行用户已就绪：$RUNNER_USER"
echo "工作区目录：$WORKSPACE_ROOT"
echo "请重启机器人服务（例如 systemctl restart maodou）让进程拿到新的附加组；"
echo "并在 .env 中确认 MAODOU_WORKSPACE_ROOT 与 MAODOU_WORKSPACE_EXEC_USER 和上面一致。"

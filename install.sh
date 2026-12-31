#!/bin/sh
# HT 家族 V2 · 一键安装 / 卸载
#
# 用法：
#   ./install.sh                    # 装到 ~/.claude/skills
#   ./install.sh --dir <目录>        # 装到指定 skills 目录（如项目里 .claude/skills）
#   ./install.sh --uninstall        # 卸载本仓装进去的技能目录
#   ./install.sh --dry-run          # 只打印会做什么，不写盘
#
# 安装是幂等的：重复跑只覆盖本仓的 2 个目录（ht-req-workflow-v2 入口 + ht-shared-v2 共享内核），
# 不碰其他技能；目录名带 -v2，可以和 V1 仓同时安装互不覆盖。
# 若目标目录里已有同名目录但不是本仓装的，会先备份成 <名字>.bak-<时间戳> 再安装。

set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
SRC="$ROOT/skills"
TARGET="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/skills"
MODE=install
DRY=0
MARKER=.ht-family-design-v2

usage() {
  sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'
}

while [ $# -gt 0 ]; do
  case "$1" in
    --dir) [ $# -ge 2 ] || { echo "缺 --dir 的路径"; exit 2; }; TARGET="$2"; shift 2 ;;
    --uninstall) MODE=uninstall; shift ;;
    --dry-run) DRY=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "未知参数：$1"; usage; exit 2 ;;
  esac
done

[ -d "$SRC" ] || { echo "找不到 skills 目录：$SRC"; exit 1; }
command -v python3 >/dev/null 2>&1 || echo "提示：没找到 python3，调度器和门禁脚本需要它"

NAMES=""
for d in "$SRC"/*/; do
  [ -d "$d" ] || continue
  NAMES="$NAMES $(basename "$d")"
done

if [ "$MODE" = uninstall ]; then
  for n in $NAMES; do
    if [ -d "$TARGET/$n" ]; then
      if [ ! -f "$TARGET/$n/$MARKER" ]; then
        echo "跳过 ${TARGET}/${n}：不是本仓装的（没有 ${MARKER} 标记）"
        continue
      fi
      if [ "$DRY" = 1 ]; then echo "[dry-run] rm -rf $TARGET/$n"; else rm -rf "$TARGET/$n"; echo "已删除 $TARGET/$n"; fi
    fi
  done
  echo "卸载完成：$TARGET"
  exit 0
fi

if [ "$DRY" = 1 ]; then
  echo "[dry-run] 会安装到：$TARGET"
  for n in $NAMES; do echo "  - $n"; done
  exit 0
fi

mkdir -p "$TARGET"
count=0
for n in $NAMES; do
  if [ -e "$TARGET/$n" ]; then
    if [ -f "$TARGET/$n/$MARKER" ]; then
      rm -rf "$TARGET/$n"
    else
      bak="$TARGET/$n.bak-$(date +%Y%m%d-%H%M%S)"
      mv "$TARGET/$n" "$bak"
      echo "注意：${TARGET}/${n} 已存在且不是本仓装的，已备份到：${bak}"
    fi
  fi
  cp -R "$SRC/$n" "$TARGET/$n"
  : > "$TARGET/$n/$MARKER"
  count=$((count + 1))
done

# 装完自检：每个技能目录下必须有 SKILL.md
missing=0
for n in $NAMES; do
  if [ ! -f "$TARGET/$n/SKILL.md" ]; then echo "缺 SKILL.md：$TARGET/$n"; missing=$((missing + 1)); fi
done

echo "已安装 ${count} 个目录到：$TARGET"
echo "重启会话后可在 Claude Code 里输入 /ht-req-workflow-v2 使用"
if [ "$missing" -gt 0 ]; then echo "安装自检失败：缺 ${missing} 个 SKILL.md"; exit 1; fi

#!/system/bin/sh
# 在手机上用 magiskboot 把新内核 Image 重打包进 PixelOS 原厂 boot 镜像
# 用法: repack_on_device.sh <Image> <boot_stock.img> <out.img>
#
# 注意：工作目录必须每次唯一。历史上用固定的 /data/local/tmp/repack，
# 一旦上次是 root 建的，这次 shell 身份就 rm 不掉（Permission denied）。
set -e
IMG="$1"
BOOT="$2"
OUT="$3"

[ -f "$IMG" ] || { echo "no Image: $IMG"; exit 1; }
[ -f "$BOOT" ] || { echo "no boot: $BOOT"; exit 1; }

WORK=$(mktemp -d /data/local/tmp/repack.XXXXXX 2>/dev/null) || WORK="/data/local/tmp/repack.$$"
mkdir -p "$WORK"
trap 'rm -rf "$WORK"' EXIT INT TERM

cp "$BOOT" "$WORK/boot.img"
cd "$WORK" || exit 1

KB=/data/local/tmp/kb/magiskboot
[ -x "$KB" ] || { echo "magiskboot missing at $KB"; exit 1; }

echo "--- unpack ---"
"$KB" unpack -h boot.img | tail -5

echo "--- replace kernel ---"
ls -l kernel 2>/dev/null || true
cp "$IMG" kernel
ls -l kernel

echo "--- repack ---"
"$KB" repack boot.img "$OUT" | tail -5
ls -l "$OUT"
echo "repack done: $OUT"

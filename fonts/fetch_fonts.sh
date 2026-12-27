#!/bin/sh
# 下载并校验随包字体（.ttf 不进 git，见 .gitignore）。来源均为 google/fonts 官方仓库，OFL 授权。
# 用法：sh fonts/fetch_fonts.sh [目标目录，默认本脚本所在目录]
set -eu
DIR="${1:-$(cd "$(dirname "$0")" && pwd)}"
BASE="https://raw.githubusercontent.com/google/fonts/main/ofl"
mkdir -p "$DIR"
fail=0
while read -r name path sum; do
  [ -z "$name" ] && continue
  f="$DIR/$name"
  if [ ! -f "$f" ] || [ "$(shasum -a 256 "$f" | cut -d' ' -f1)" != "$sum" ]; then
    curl -fsSL "$BASE/$path" -o "$f.part" && mv "$f.part" "$f"
  fi
  if [ "$(shasum -a 256 "$f" | cut -d' ' -f1)" = "$sum" ]; then
    echo "OK   $name"
  else
    echo "FAIL $name（校验值不符）"; fail=1
  fi
done <<'EOF'
NotoSerifSC-Variable.ttf notoserifsc/NotoSerifSC%5Bwght%5D.ttf 050080d9255a86808f2945bffac582b31ef32bc36411ce29563b4961670c66f9
NotoSansSC-Variable.ttf notosanssc/NotoSansSC%5Bwght%5D.ttf a3041811a78c361b1de50f953c805e0244951c21c5bd412f7232ef0d899af0da
ZCOOLKuaiLe-Regular.ttf zcoolkuaile/ZCOOLKuaiLe-Regular.ttf 812a6fc1fe54b6d73a419245c32dfeba8aa33104d5be90d1cf6af082007cb71d
MaShanZheng-Regular.ttf mashanzheng/MaShanZheng-Regular.ttf 6d2546bb189c732a8ca29af9e22457b152387d158aa459e4ac2ce1e51788b7fb
EOF
exit $fail

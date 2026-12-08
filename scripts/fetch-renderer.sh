#!/bin/sh
# Prepare the MapLibre Native renderer in renderer/ (run once, needs internet;
# the result works offline and is copied into the .deb by packaging/build-deb.sh).
#
# 1. npm installs @maplibre/maplibre-gl-native (prebuilt binary for this arch and node ABI).
# 2. The binary is built for Ubuntu 24.04. Debian 13 lacks three of its libraries in the
#    exact versions it needs (ICU 74, libjpeg8, and libpng 1.6.43: mbgl aborts on any other
#    libpng version), so we take them from the official Ubuntu 24.04 packages into
#    renderer/lib/, which the engine puts on LD_LIBRARY_PATH for the helper only.
#
# System packages needed at runtime: nodejs libopengl0 libgl1 libuv1t64 libcurl4t64
# libwebp7 xvfb (see packaging/debian/control).
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
R="$ROOT/renderer"
ARCH="$(dpkg --print-architecture)"
case "$ARCH" in
  amd64) MIRROR="http://archive.ubuntu.com/ubuntu"; TRIPLET="x86_64-linux-gnu" ;;
  arm64) MIRROR="http://ports.ubuntu.com/ubuntu-ports"; TRIPLET="aarch64-linux-gnu" ;;
  *) echo "unsupported architecture: $ARCH" >&2; exit 1 ;;
esac

# Ubuntu 24.04 (noble) packages; same versions in both mirrors.
DEBS="
pool/main/i/icu/libicu74_74.2-1ubuntu3_${ARCH}.deb
pool/main/libj/libjpeg-turbo/libjpeg-turbo8_2.1.5-2ubuntu2_${ARCH}.deb
pool/main/libp/libpng1.6/libpng16-16t64_1.6.43-5build1_${ARCH}.deb
"
# Must match REQUIRED_LIBS in backend/app/render/maplibre_native.py and the check in build-deb.sh.
LIBS="libicuuc.so.74 libicui18n.so.74 libicudata.so.74 libjpeg.so.8 libpng16.so.16"

echo "== npm install ($ARCH, node $(node -v))"
cd "$R"
if [ -f package-lock.json ]; then npm ci --omit=dev --no-audit --no-fund; else npm install --omit=dev --no-audit --no-fund; fi

echo "== Ubuntu 24.04 libraries -> renderer/lib"
# Built in a temporary folder and moved into place only after the check, so a failed
# download never leaves a half-empty renderer/lib behind (make deb would package it).
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/lib"
for d in $DEBS; do
  f="$TMP/$(basename "$d")"
  echo "   $MIRROR/$d"
  # python3 instead of curl: always installed (the backend needs it), curl often is not.
  python3 -c 'import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])' "$MIRROR/$d" "$f"
  dpkg-deb -x "$f" "$TMP/x"   # extract only, no maintainer scripts
done
for so in $LIBS; do
  cp -L "$TMP/x/usr/lib/$TRIPLET/$so" "$TMP/lib/$so"
done
cp "$TMP/x/usr/share/doc/libicu74/copyright" "$TMP/lib/LICENSE.icu"
cp "$TMP/x/usr/share/doc/libjpeg-turbo8/copyright" "$TMP/lib/LICENSE.libjpeg-turbo"
cp "$TMP/x/usr/share/doc/libpng16-16t64/copyright" "$TMP/lib/LICENSE.libpng"

echo "== check"
NODE="$(find "$R/node_modules/@maplibre/maplibre-gl-native/lib" -name mbgl.node | head -1)"
[ -n "$NODE" ] || { echo "mbgl.node not found: npm did not install the prebuilt binary"; exit 1; }
MISSING="$(LD_LIBRARY_PATH="$TMP/lib" ldd "$NODE" | grep 'not found' || true)"
if [ -n "$MISSING" ]; then
  echo "missing libraries (apt install them):"; echo "$MISSING"; exit 1
fi
rm -rf "$R/lib"
mv "$TMP/lib" "$R/lib"
du -sh "$R/node_modules" "$R/lib"
echo "OK. Set [render] engine = \"maplibre\" in config.toml."

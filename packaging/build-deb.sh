#!/bin/sh
# Build a .deb for the current architecture (amd64 or arm64).
# Run on the target architecture (or in a matching container) after `make frontend`.
set -eu

ROOT=$(cd "$(dirname "$0")/.." && pwd)
BASE_VERSION=$(python3 -c "import re;print(re.search(r'\"(.+)\"', open('$ROOT/backend/app/__init__.py').read()).group(1))")
# Every commit gets its own, increasing package version: <base>+git<commit count>.g<hash>[.dirty].
# Debian orders 0.1.3 < 0.1.3+git23.g1234abc < 0.1.3+git24.g5678def < 0.1.4.
VERSION=$BASE_VERSION
if git -C "$ROOT" rev-parse --git-dir >/dev/null 2>&1; then
    COUNT=$(git -C "$ROOT" rev-list --count HEAD)
    HASH=$(git -C "$ROOT" rev-parse --short=7 HEAD)
    VERSION="$BASE_VERSION+git$COUNT.g$HASH"
    git -C "$ROOT" diff --quiet HEAD -- || VERSION="$VERSION.dirty"
fi
ARCH=$(dpkg --print-architecture)
STAGE="$ROOT/build/osm-tilegen_${VERSION}_${ARCH}"

[ -f "$ROOT/frontend/dist/index.html" ] || { echo "Najpierw: make frontend"; exit 1; }
[ -d "$ROOT/renderer/node_modules/@maplibre/maplibre-gl-native" ]     || { echo "Najpierw: make renderer (scripts/fetch-renderer.sh)"; exit 1; }
for so in libicuuc.so.74 libicui18n.so.74 libicudata.so.74 libjpeg.so.8 libpng16.so.16; do
    [ -s "$ROOT/renderer/lib/$so" ]         || { echo "Brak renderer/lib/$so: uruchom ponownie make renderer i sprawdź, czy kończy się 'OK'"; exit 1; }
done

rm -rf "$STAGE"
install -d "$STAGE/DEBIAN" "$STAGE/usr/lib/osm-tilegen" "$STAGE/usr/share/osm-tilegen" \
    "$STAGE/lib/systemd/system"

cp -r "$ROOT/backend/app" "$STAGE/usr/lib/osm-tilegen/"
find "$STAGE/usr/lib/osm-tilegen" -name __pycache__ -prune -exec rm -rf {} +
# /api/health reports the full package version.
sed -i "s/^__version__ = \".*\"/__version__ = \"$VERSION\"/" "$STAGE/usr/lib/osm-tilegen/app/__init__.py"
cp -r "$ROOT/frontend/dist" "$STAGE/usr/share/osm-tilegen/ui"
cp -r "$ROOT/styles" "$STAGE/usr/share/osm-tilegen/styles"
cp -r "$ROOT/tilemaker" "$STAGE/usr/share/osm-tilegen/tilemaker"
# MapLibre Native helper: node script, prebuilt binary (this arch), Ubuntu 24.04 libs it needs.
install -d "$STAGE/usr/lib/osm-tilegen/renderer"
cp -r "$ROOT/renderer/helper.js" "$ROOT/renderer/package.json" "$ROOT/renderer/node_modules"     "$ROOT/renderer/lib" "$STAGE/usr/lib/osm-tilegen/renderer/"
cp "$ROOT/packaging/config.toml.example" "$STAGE/usr/share/osm-tilegen/"
cp "$ROOT/packaging/systemd/"*.service "$STAGE/lib/systemd/system/"

sed -e "s/@VERSION@/$VERSION/" -e "s/@ARCH@/$ARCH/" "$ROOT/packaging/debian/control" > "$STAGE/DEBIAN/control"
for s in postinst prerm postrm; do
    install -m 0755 "$ROOT/packaging/debian/$s" "$STAGE/DEBIAN/$s"
done

dpkg-deb --build --root-owner-group "$STAGE"
echo "Gotowe: $STAGE.deb"

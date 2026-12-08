#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-only
set -euo pipefail
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
DEST="$ROOT/dist"
NAME=immich-local-backup-unraid-test-20261208-r17
IMAGE=immich-local-backup:unraid-test-20261208-r17
mkdir -p "$DEST"
STAGE=$(mktemp -d)
trap 'rm -rf -- "$STAGE"' EXIT
mkdir "$STAGE/$NAME"
cp "$ROOT/packaging/unraid-test.sh" "$ROOT/packaging/unraid-native.xml" "$STAGE/$NAME/"
cp "$ROOT/packaging/unraid-pilot.xml.example" "$STAGE/$NAME/unraid.xml"
cp "$ROOT/docs/UNRAID-TEST.md" "$STAGE/$NAME/START-HERE.md"
cp "$ROOT/docs/RELEASING.md" "$STAGE/$NAME/NATIVE-UNRAID.md"
cp "$ROOT/docs/GUI.md" "$STAGE/$NAME/GUI.md"
cp "$ROOT/docs/VALIDATION.md" "$STAGE/$NAME/VALIDATION.md"
cp "$ROOT/README.md" "$STAGE/$NAME/APP-README.md"
cp "$ROOT/LICENSE" "$STAGE/$NAME/LICENSE"
cp "$ROOT/NOTICE.md" "$STAGE/$NAME/NOTICE.md"
cp "$ROOT/engine/ARCHIVER-LICENSE" "$STAGE/$NAME/ARCHIVER-LICENSE"
docker tag immich-local-backup:0.1.0-dev "$IMAGE"
docker save --output "$STAGE/$NAME/image.tar" "$IMAGE"
docker run --rm --network none --read-only --cap-drop=ALL --entrypoint cat "$IMAGE" /usr/share/immich-local-backup/source.tar.gz > "$STAGE/$NAME/source.tar.gz"
(cd "$STAGE/$NAME" && sha256sum image.tar unraid-test.sh unraid.xml unraid-native.xml START-HERE.md NATIVE-UNRAID.md GUI.md APP-README.md VALIDATION.md LICENSE NOTICE.md ARCHIVER-LICENSE source.tar.gz > SHA256SUMS)
tar -czf "$DEST/$NAME.tar.gz.part" -C "$STAGE" "$NAME"
mv "$DEST/$NAME.tar.gz.part" "$DEST/$NAME.tar.gz"
(cd "$DEST" && sha256sum "$NAME.tar.gz" > "$NAME.tar.gz.sha256")
echo "$DEST/$NAME.tar.gz"
du -h "$DEST/$NAME.tar.gz"

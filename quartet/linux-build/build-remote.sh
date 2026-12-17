#!/bin/sh
# Runs on the Mac: copies a clean export of a commit to the build machine, builds there, brings the results back.
#   BUILD_HOST=<ssh host> sh quartet/linux-build/build-remote.sh [COMMIT] [NAME]        results in quartet/linux-build/out/NAME/
# It never talks to the FM-1.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd); REPO=$(cd "$HERE/../.." && pwd)
COMMIT=$(git -C "$REPO" rev-parse "${1:-v1.2.0}^{commit}"); NAME=${2:-sf2player}
[ -f "$HERE/local.env" ] && . "$HERE/local.env"
HOST=${BUILD_HOST:?set BUILD_HOST to the ssh name of the Linux build machine}; REMOTE=${BUILD_DIR:-src/fm1-sf2-build}
ssh "$HOST" "rm -rf $REMOTE && mkdir -p $REMOTE/tree $REMOTE/tools"
git -C "$REPO" archive "$COMMIT" | ssh "$HOST" "tar -x -C $REMOTE/tree"
scp -q "$HERE/remote-build.sh" "$HERE/make_linux_scripts.py" "$HOST:$REMOTE/tools/"
ssh "$HOST" sh -s <<EOS 2>&1 | tee "$HERE/build.log"
${REMOTE_ENV:-} sh \$HOME/$REMOTE/tools/remote-build.sh \$HOME/$REMOTE/tree $NAME
EOS
OUT=$HERE/out/$NAME; mkdir -p "$OUT"
for f in dist/$NAME.fwsc dist/$NAME.txt fm1_open/build/dx7/firmware-report.json fm1_open/build/dx7/build-identity.json \
         fm1_open/build/dx7/package-report.json fm1_open/build/dx7/sdk.map; do
    scp -q "$HOST:$REMOTE/tree/$f" "$OUT/" || echo "missing: $f"
done
mv "$HERE/build.log" "$OUT/build.log"
echo "$COMMIT" > "$OUT/commit.txt"
ls -l "$OUT"; shasum -a 256 "$OUT/$NAME.fwsc"

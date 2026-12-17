#!/bin/sh
# Runs ON the Linux build machine (NixOS aarch64): builds the fm1-sf2 firmware exactly as upstream's workflow does
# (build_fw.ps1 -Name sf2player -Bank banks/default.fm1b), with the Linux JieLi toolchain in an x86-64 container.
#   sh realix-build.sh TREE [NAME] [extra build_fw.ps1 arguments]
# Needs: nix, docker (through ~/fm1-shim/docker, which mounts the x86-64 emulator), and the JieLi Linux toolchain that
# the fm1-claire-piano tree fetched (JIELI_TC overrides the path).
set -eu
TREE=$(cd "$1" && pwd); shift
NAME=${1:-sf2player}; [ $# -gt 0 ] && shift
HERE=$(cd "$(dirname "$0")" && pwd)
TC=${JIELI_TC:-$(ls -d "$HOME"/src/fm1-claire-piano/base/.toolchain/jieli/jieli-linux-toolchains-* | tail -1)}
[ -x "$TC/pi32v2/bin/clang" ] || { echo "no JieLi Linux toolchain at $TC" >&2; exit 1; }
OUT=$TREE/.linux-build
CTR=fm1sf2-tc-$(printf %s "$TREE$TC" | cksum | cut -d' ' -f1)
rm -rf "$OUT"; mkdir -p "$OUT/pi32/bin"

# the long-lived toolchain container: the tree at its own path, the toolchain read-only, no network
docker rm -f "$CTR" >/dev/null 2>&1 || true
"$HOME"/fm1-shim/docker run -d --rm --name "$CTR" --platform linux/amd64 --network none --cap-drop ALL \
    --user "$(id -u):$(id -g)" -v "$TREE:$TREE" -v "$TC:/opt/jieli:ro" debian:bookworm-slim sleep 7200 >/dev/null
trap 'docker rm -f "$CTR" >/dev/null 2>&1 || true' EXIT

# the names Build.ps1 calls, as shims onto the Linux tools
shim() { printf '#!/bin/sh\nexec docker exec -w "$PWD" %s /opt/jieli/pi32v2/bin/%s "$@"\n' "$CTR" "$2" > "$OUT/pi32/bin/$1"; chmod +x "$OUT/pi32/bin/$1"; }
shim clang.exe clang; shim llvm-nm.exe nm; shim llvm-objcopy.exe objcopy
: > "$OUT/pi32/bin/LLVMgold.dll"
cat > "$OUT/pi32/bin/pi32v2-ld.exe" <<SH
#!/bin/sh
# the plugin is named by its Windows path: give the Linux one instead
n=\$#; i=0
while [ \$i -lt \$n ]; do
    a=\$1; shift; i=\$((i+1))
    case \$a in */LLVMgold.dll) a=/opt/jieli/pi32v2/bin/LLVMgold.so;; esac
    set -- "\$@" "\$a"
done
exec docker exec -w "\$PWD" $CTR /opt/jieli/pi32v2/bin/ld "\$@"
SH
chmod +x "$OUT/pi32/bin/pi32v2-ld.exe"

docker exec "$CTR" /opt/jieli/pi32v2/bin/clang --version | head -2

exec nix shell nixpkgs#powershell nixpkgs#nodejs nixpkgs#python3 -c sh -c '
    set -eu
    tree=$1 out=$2 here=$3 name=$4; shift 4
    python3 "$here/make_linux_scripts.py" "$tree" "$out"
    cd "$tree"
    pwsh -NoProfile -NonInteractive -File "$out/build_fw.ps1" -Name "$name" -Toolchain "$out/pi32" -Bank banks/default.fm1b "$@"
' sh "$TREE" "$OUT" "$HERE" "$NAME" "$@"

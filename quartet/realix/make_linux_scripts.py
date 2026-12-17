#!/usr/bin/env python3
"""Writes copies of upstream's build_fw.ps1 and fm1_open/sdk/Build.ps1 that run under PowerShell on Linux.

usage: make_linux_scripts.py TREE OUTDIR

The two scripts are upstream's, unchanged in what they compile, link, check and package. The copies differ only in:
  - paths: '\\' separators become '/', and $PSScriptRoot becomes the real folder (the copies live outside the tree's
    sdk/ folder, because Build.ps1 refuses any file in sdk/ that its manifest does not list);
  - the toolchain hash check: it pins the Windows 2.5.3 binaries, and here the Linux build of the same compiler runs.
Every replacement must match exactly once, or this stops: a new upstream version that moves these lines is noticed.
Nothing in the tree is modified."""
import sys
from pathlib import Path

tree, out = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
out.mkdir(parents=True, exist_ok=True)


def swap(text, old, new, count=1):
    if text.count(old) != count:
        sys.exit(f"make_linux_scripts: expected {count} of {old!r}, found {text.count(old)}")
    return text.replace(old, new)


# fm1_open/sdk/Build.ps1
b = (tree / "fm1_open/sdk/Build.ps1").read_text(encoding="utf-8")
b = swap(b, "$root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))", f"$root = '{tree}/fm1_open'")
b = swap(b, "$sdk = $PSScriptRoot", "$sdk = \"$root/sdk\"")
b = swap(b, "if ($manifest.external_toolchain) {", "if ($false) {   # Linux: the Windows toolchain's hashes do not apply")
b = swap(b, "$full.StartsWith($sdk + '\\',", "$full.StartsWith($sdk + '/',")
b = swap(b, "(Join-Path $root 'app/synth'))+'\\')", "(Join-Path $root 'app/synth'))+'/')")
b = swap(b, "$objectDirectory.StartsWith($root + '\\build\\',", "$objectDirectory.StartsWith($root + '/build/',")
(out / "Build.ps1").write_text(b, encoding="utf-8")

# build_fw.ps1
f = (tree / "build_fw.ps1").read_text(encoding="utf-8")
f = swap(f, "$root = $PSScriptRoot", f"$root = '{tree}'")
f = swap(f, "./sdk/Build.ps1 -FirmwareOnly", f"& '{out}/Build.ps1' -FirmwareOnly", 2)
lines = []
for line in f.split("\n"):
    if "-match" not in line and not line.lstrip().startswith("#"):      # the one regular expression keeps its \d
        line = line.replace("\\", "/")
    lines.append(line)
(out / "build_fw.ps1").write_text("\n".join(lines), encoding="utf-8")
print(f"make_linux_scripts: wrote {out}/Build.ps1 and {out}/build_fw.ps1")

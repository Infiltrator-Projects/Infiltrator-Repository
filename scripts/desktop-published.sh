#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail
base=https://infiltrator-projects.github.io/Infiltrator-Repository
index=dists/beta/main/binary-amd64/Packages
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
files=()
for package in image-viewer graphics intuition gadtools asl; do
    file=$(build/repository-tool app-field public/catalogue/apps.json "$package" asset)
    version=$(build/repository-tool app-field public/catalogue/apps.json "$package" version)
    [[ "$file" == "${package}_${version}_amd64.deb" ]]
    digest=$(sha256sum "public/pool/main/$file" | cut -d' ' -f1)
    awk -v RS='' -v f="Filename: pool/main/$file" -v h="SHA256: $digest" '
        index("\n" $0 "\n", "\n" f "\n") && index("\n" $0 "\n", "\n" h "\n") { n++ }
        END {exit n!=1}' "public/$index"
    deb="public/pool/main/$file"
    [[ $(build/repository-tool app-field public/catalogue/apps.json "$package" sha256) == "$digest" ]]
    [[ $(dpkg-deb -f "$deb" Package) == "$package" && $(dpkg-deb -f "$deb" Version) == "$version" ]]
    [[ -z $(dpkg-deb -f "$deb" Depends Pre-Depends Recommends Suggests Enhances) ]]
    case "$package" in
        image-viewer) target='./Programs/Image Viewer'; symbol="" ;;
        graphics) target=./System/Libraries/Interface/Graphics.so; symbol=RectFill ;;
        intuition) target=./System/Libraries/Interface/Intuition.so; symbol=OpenWindow ;;
        gadtools) target=./System/Libraries/Interface/GadTools.so; symbol=CreateMenusA ;;
        asl) target=./System/Libraries/Interface/ASL.so; symbol=AslRequest ;;
    esac
    modules=$(dpkg-deb --fsys-tarfile "$deb" | tar -tf - | awk '/\.so($|\.)/ { print }')
    if [[ -n "$symbol" ]]; then
        [[ "$modules" == "$target" ]]
    else
        [[ -z "$modules" ]]
    fi
    dpkg-deb --fsys-tarfile "$deb" | tar -xOf - "$target" > "$work/binary"
    [[ -s "$work/binary" && $(stat -c %s "$work/binary") -le 67108864 ]]
    readelf -dW "$work/binary" | awk '
        /\(NEEDED\)/ && $NF !~ /^\[(lib(c|stdc\+\+|m|gcc_s)\.so\.[0-9]+|ld-linux-x86-64\.so\.2)\]$/ { exit 1 }'
    if [[ -n "$symbol" ]]; then
        nm -D --defined-only "$work/binary" | awk -v symbol="$symbol" '$2=="T" && $3==symbol { n++ } END { exit n!=1 }'
    fi
    files+=("$file")
done
if [[ ${1:-} == --staged ]]; then exit 0; fi
for attempt in {1..24}; do
    ref="$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT-$attempt"
    if curl -fsSL --max-time 20 "$base/$index.gz?build=$ref" | cmp -s - "public/$index.gz" &&
       curl -fsSL --max-time 20 "$base/catalogue/apps.json?build=$ref" | cmp -s - public/catalogue/apps.json; then
        ok=true
        for file in "${files[@]}"; do
            if curl -fsSL --max-time 30 "$base/pool/main/$file?build=$ref" | cmp -s - "public/pool/main/$file"; then
                echo "Published $file"
            else
                ok=false
            fi
        done
        if [[ $ok == true ]]; then exit 0; fi
    fi
    sleep 5
done
exit 1

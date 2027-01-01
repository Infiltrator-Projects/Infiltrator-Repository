#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail
base=https://infiltrator-projects.github.io/Infiltrator-Repository
index=dists/beta/main/binary-amd64/Packages
files=()
for package in image-viewer infiltrator-file-requester; do
    file=$(build/repository-tool app-field public/catalogue/apps.json "$package" asset)
    version=$(build/repository-tool app-field public/catalogue/apps.json "$package" version)
    [[ "$file" == "${package}_${version}_amd64.deb" ]]
    digest=$(sha256sum "public/pool/main/$file" | cut -d' ' -f1)
    awk -v RS='' -v f="Filename: pool/main/$file" -v h="SHA256: $digest" '
        index("\n" $0 "\n", "\n" f "\n") && index("\n" $0 "\n", "\n" h "\n") { n++ }
        END {exit n!=1}' "public/$index"
    files+=("$file")
done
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

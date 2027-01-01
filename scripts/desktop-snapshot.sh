#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Reuse only an intact, already deployed main-branch artifact from this workflow.
set -euo pipefail
api="repos/$GITHUB_REPOSITORY"
base=https://infiltrator-projects.github.io/Infiltrator-Repository
work=$(mktemp -d "$RUNNER_TEMP/desktop-release.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
gh api "$api/actions/workflows/publish.yml/runs?branch=main&status=success&per_page=1" > "$work/runs"
read -r id sha < <(jq -er --arg repo "$GITHUB_REPOSITORY" '
  .workflow_runs[0] | select(.head_branch=="main" and .head_repository.full_name==$repo and
    .conclusion=="success" and .event!="pull_request") | [.id,.head_sha] | @tsv' "$work/runs")
[[ $id =~ ^[0-9]+$ && $sha =~ ^[a-f0-9]{40}$ ]]
gh api "$api/compare/$sha...$GITHUB_SHA" > "$work/diff"
jq -e '
  .status=="ahead" and (.files|length)<300 and
  any(.files[]; .filename=="catalogue/apps-source.json") and
  all(.files[]; .status=="modified" and (.filename=="README.md" or .filename=="catalogue/apps-source.json" or
      .filename=="catalogue/native-installers-v4.json"))' "$work/diff" >/dev/null
gh api -H "Accept: application/vnd.github.raw+json" "$api/contents/catalogue/apps-source.json?ref=$sha" > "$work/catalogue"
jq -e --slurpfile old "$work/catalogue" '
  def desktop: .id=="image-viewer" or .id=="intuition" or .id=="gadtools" or .id=="asl" or .id=="graphics";
  def stable: map(if desktop then del(.minimum_version,.description) else . end);
  def desktop_versions: map(select(desktop) | [.id,.minimum_version]);
  (stable==($old[0]|stable)) and (desktop_versions|length)==5 and
    (desktop_versions!=($old[0]|desktop_versions))' catalogue/apps-source.json >/dev/null
gh api "$api/actions/runs/$id/artifacts?per_page=100" > "$work/artifacts"
read -r artifact digest < <(jq -er --arg sha "$sha" '
  [.artifacts[] | select(.expired==false and .workflow_run.head_sha==$sha and
    (.name|test("^github-pages-[0-9]+$")))] | max_by(.id) | [.id,.digest] | @tsv' "$work/artifacts")
[[ $artifact =~ ^[0-9]+$ && $digest =~ ^sha256:[a-f0-9]{64}$ ]]
gh api "$api/actions/artifacts/$artifact/zip" > "$work/site.zip"
printf '%s  %s\n' "${digest#sha256:}" "$work/site.zip" | sha256sum --check --status
mkdir -p build
mkdir build/previous
unzip -p "$work/site.zip" artifact.tar | tar -xf - --no-same-owner -C build/previous
for item in catalogue/repository.json catalogue/apps.json dists/beta/main/binary-amd64/Packages.gz; do
    curl -fsSL --max-time 25 "$base/$item?published=$GITHUB_RUN_ID" | cmp -s - "build/previous/$item"
done
for item in catalogue/native-installers{,-v2,-v3}.json catalogue/apt-index-history.tsv dists/alpha/main/binary-amd64/Packages assets/site.css; do
    test -s "build/previous/$item"
done
cmp -s build/previous/dists/{alpha,beta}/main/binary-amd64/Packages
echo "Reusing previously published repository from $sha"

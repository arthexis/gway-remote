#!/usr/bin/env bash
# Hosted admission only; no ABB credentials or production actions.
set -euo pipefail
[[ $# == 2 ]] || exit 2
mode="$1"; expected="$2"
case "$mode" in
  preview) [[ -z "$expected" ]] || exit 2; exit 0 ;;
  deploy) [[ "$expected" =~ ^[a-f0-9]{40}$ ]] ||
    { echo "Reports deploy requires an exact SHA" >&2; exit 2; } ;;
  *) echo "Reports supports only preview or deploy" >&2; exit 2 ;;
esac
main=$(git ls-remote https://github.com/arthexis/ocpp-reports.git refs/heads/main | cut -f1)
[[ "$main" == "$expected" ]] || { echo "Reports main moved; no deployment" >&2; exit 4; }
# Reports CI is PR-only except for explicit dispatch. Do not substitute a PR
# head or an older success for the latest main run for this exact commit.
result=$(gh api --method GET repos/arthexis/ocpp-reports/actions/workflows/ci.yml/runs \
  -f branch=main -f event=workflow_dispatch -f "head_sha=$expected" -F per_page=1 \
  --jq '.workflow_runs[0] | [.head_sha, .head_branch, .event, .status, .conclusion] | join(" ")')
[[ "$result" == "$expected main workflow_dispatch completed success" ]] ||
  { echo "Reports SHA has no latest successful main CI dispatch" >&2; exit 4; }
echo "Admitted Reports main: $expected"

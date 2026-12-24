#!/usr/bin/env bash
# Acquire one content-addressed Docker Official Debian image. Stdout is the
# selected reference; pull diagnostics go to stderr for the runner log.
set -euo pipefail

image=${1:?expected a Debian tag and SHA-256 digest}
attempts=${2:-1}
if [[ ! "$image" =~ ^[a-z0-9][a-z0-9.-]*@sha256:[a-f0-9]{64}$ ]]; then
  echo "Expected a pinned Debian manifest: $image" >&2
  exit 2
fi
case "$attempts" in
  1|2|3) ;;
  *) echo "Expected 1–3 pull attempts" >&2; exit 2 ;;
esac

for ((attempt=1; attempt<=attempts; attempt++)); do
  for registry in public.ecr.aws/docker/library/debian docker.io/library/debian; do
    ref="${registry}:${image}"
    if docker pull "$ref" >&2; then
      printf '%s\n' "$ref"
      exit 0
    fi
    echo "::warning::Debian image pull failed: $ref" >&2
  done
  if (( attempt < attempts )); then
    sleep "$((attempt * 15))"
  fi
done
echo "Unable to acquire pinned Debian image: $image" >&2
exit 1

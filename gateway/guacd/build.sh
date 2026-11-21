#!/usr/bin/env bash
set -euo pipefail

if [[ $# -lt 2 || $# -gt 3 || ! $2 =~ ^remote-ops/guacd:[a-z0-9][a-z0-9._-]+$ ]]; then
    printf 'Usage: bash %s UPSTREAM_CHECKOUT remote-ops/guacd:CANDIDATE_TAG [EVIDENCE_DIR]\n' \
        "$0" >&2
    exit 2
fi

upstream=$1
image=$2
evidence_dir=${3:-}
revision=1f664e08feae6e7d15d8146b78acab2e6fb470ae
stock_image=guacamole/guacd:1.6.0
stock_id=sha256:8974eaa9ba32f713daf311e7cc8cd7e4cdfba1edea39eed75524e78ef4b08f4f
recipe=$(cd -- "$(dirname -- "$0")" && pwd)
patch=$recipe/shared-drive.patch

require_stock() {
    if [[ $(docker image inspect --format '{{.Id}}|{{.Os}}|{{.Architecture}}' "$stock_image") \
        != "$stock_id|linux|amd64" ]]; then
        printf 'Required local stock image is %s (%s, linux/amd64)\n' \
            "$stock_image" "$stock_id" >&2
        exit 2
    fi
}

if [[ $(git -C "$upstream" rev-parse --verify HEAD) != "$revision" ]]; then
    printf 'Expected the Guacamole Server 1.6.0 release commit %s\n' "$revision" >&2
    exit 2
fi
if docker image inspect "$image" >/dev/null 2>&1; then
    printf 'Candidate image already exists: %s\n' "$image" >&2
    exit 2
fi
if [[ -n $evidence_dir && -e $evidence_dir ]]; then
    printf 'Evidence directory already exists: %s\n' "$evidence_dir" >&2
    exit 2
fi
require_stock

stage=$(mktemp -d)
container=
cleanup() {
    if [[ -n $container ]]; then
        docker rm -f "$container" >/dev/null
    fi
    rm -rf -- "$stage"
}
trap cleanup EXIT
inputs=$stage/inputs
oci=$stage/oci
receipt=$stage/evidence
mkdir -- "$inputs" "$oci"
git -c core.autocrlf=false -c core.eol=lf -C "$upstream" archive --format=tar "$revision" \
    > "$inputs/source.lf.tar"
cp -- "$patch" "$inputs/shared-drive.patch"
cp -- "$recipe/compile-stock-rdp.sh" "$inputs/compile.sh"
read -r patch_digest _ < <(sha256sum "$inputs/shared-drive.patch")

container=$(docker create --pull never --platform linux/amd64 --user 0 \
    --cpus 2 --memory 1200m --memory-swap 1200m --pids-limit 128 \
    --security-opt no-new-privileges \
    --mount "type=bind,source=$inputs,target=/compile-input,readonly" \
    --entrypoint /bin/sh "$stock_id" /compile-input/compile.sh)
timeout 15m docker start -a "$container"
[[ $(docker inspect --format '{{.State.Status}}|{{.State.ExitCode}}' "$container") == 'exited|0' ]]
docker cp "$container:/tmp/fe010-candidate/artifacts" "$oci/artifacts"
docker cp "$container:/tmp/fe010-candidate/evidence" "$receipt"
(
    cd -- "$oci/artifacts"
    sha256sum --check "$receipt/patched-artifacts-sha256.txt"
)
[[ $(grep -c 'compatible$' "$receipt/elf-compatibility.txt") == 3 ]]
[[ $(grep -c '=2.11.7$' "$receipt/pkg-config.txt") == 3 ]]

require_stock
cat > "$oci/Dockerfile" <<EOF
FROM $stock_image
LABEL org.opencontainers.image.revision="$revision" \\
      org.remoteops.guacd.base-image-id="$stock_id" \\
      org.remoteops.guacd.shared-drive.patch-sha256="$patch_digest" \\
      org.remoteops.guacd.freerdp-version="2.11.7"
COPY artifacts/ /opt/guacamole/lib/
EOF
# Use the already-loaded stock image even when the registry is unavailable.
DOCKER_BUILDKIT=0 timeout 90 docker build --pull=false --network none \
    --iidfile "$stage/candidate.id" "$oci"
candidate_id=$(cat "$stage/candidate.id")
[[ $candidate_id =~ ^sha256:[a-f0-9]{64}$ ]]
python3 -I - "$stock_id" "$candidate_id" <<'PY'
import json
import subprocess
import sys

stock, candidate = json.loads(
    subprocess.check_output(["docker", "image", "inspect", *sys.argv[1:]], text=True)
)
assert (candidate["Os"], candidate["Architecture"]) == ("linux", "amd64")
assert candidate["RootFS"]["Layers"][:-1] == stock["RootFS"]["Layers"]
for field in ("User", "Env", "Entrypoint", "Cmd", "WorkingDir", "Healthcheck", "ExposedPorts"):
    assert candidate["Config"].get(field) == stock["Config"].get(field), field
PY
cat "$receipt/freerdp-runtime-sha256.txt" "$receipt/patched-artifacts-sha256.txt" \
    | docker run --rm -i --pull never --network none --entrypoint /bin/sh "$candidate_id" -ec '
cd /opt/guacamole/lib
sha256sum -c
for artifact in libguac-client-rdp.so \
    freerdp2/libguac-common-svc-client.so freerdp2/libguacai-client.so; do
    ldd "./$artifact" > /tmp/fe010-linkage
    if grep -Eq "not found|Error relocating|Error loading shared library" /tmp/fe010-linkage; then
        cat /tmp/fe010-linkage
        exit 19
    fi
    printf "%s link-load passed\n" "$artifact"
done
/opt/guacamole/sbin/guacd -v
' | tee "$receipt/runtime-verification.txt"

if docker image inspect "$image" >/dev/null 2>&1; then
    printf 'Candidate tag was created by another build: %s\n' "$image" >&2
    exit 2
fi
docker image tag "$candidate_id" "$image"
[[ $(docker image inspect --format '{{.Id}}' "$image") == "$candidate_id" ]]
printf '%s %s linux/amd64\n' "$image" "$candidate_id" | tee "$receipt/candidate.txt"
if [[ -n $evidence_dir ]]; then
    mkdir -- "$evidence_dir"
    cp -- "$receipt"/*.txt "$oci/Dockerfile" "$evidence_dir/"
fi

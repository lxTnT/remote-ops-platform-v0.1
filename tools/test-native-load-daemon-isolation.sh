#!/usr/bin/env bash

# Runtime gate for FE-012 16C. This test exercises only a disposable dockerd
# namespace; it must never start Compose or use the acceptance daemon state.
set -Eeuo pipefail

if [[ $# -ne 1 ]]; then
    printf 'usage: sudo bash %s <owned-test-root>\n' "$0" >&2
    exit 2
fi
if [[ ${EUID} -ne 0 ]]; then
    printf 'BLOCKED_CODE=NATIVE_LOAD_TEST_REQUIRES_ROOT\n' >&2
    exit 3
fi

test_root=$1
if [[ ! ${test_root} =~ ^/opt/remote-ops-builder/[A-Za-z0-9._-]+/native-load-isolation-test$ ]]; then
    printf 'BLOCKED_CODE=NATIVE_LOAD_TEST_ROOT_INVALID\n' >&2
    exit 4
fi

docker_bin=${DOCKER_BIN:-docker}
dockerd_bin=${DOCKERD_BIN:-dockerd}
socket="/run/$(basename "$(dirname "${test_root}")")-native-load-isolation.sock"
pidfile="${test_root}/dockerd.pid"
data_root="${test_root}/data-root"
exec_root="${test_root}/exec-root"
log_file="${test_root}/dockerd.log"
before_rules="${test_root}/primary-iptables.before"
after_rules="${test_root}/primary-iptables.after"
containerd_namespace="$(basename "${test_root}")"
containerd_plugins_namespace="${containerd_namespace}-plugins"
daemon_pid=''

cleanup() {
    set +e
    if [[ -n ${daemon_pid} ]] && kill -0 "${daemon_pid}" 2>/dev/null; then
        kill -TERM "${daemon_pid}" 2>/dev/null
        for _ in $(seq 1 30); do
            kill -0 "${daemon_pid}" 2>/dev/null || break
            sleep 1
        done
        kill -KILL "${daemon_pid}" 2>/dev/null
    fi
    if [[ -n ${daemon_pid} ]]; then
        wait "${daemon_pid}" 2>/dev/null
    fi
    rm -f -- "${socket}" "${pidfile}"
    rm -rf -- "${data_root}" "${exec_root}"
}
trap cleanup EXIT

mkdir -p -- "${test_root}"
if [[ -e ${socket} || -e ${pidfile} || -e ${data_root} || -e ${exec_root} ]]; then
    printf 'BLOCKED_CODE=NATIVE_LOAD_TEST_NAMESPACE_NOT_CLEAN\n' >&2
    exit 4
fi

primary_root=$("${docker_bin}" info --format '{{.DockerRootDir}}')
if [[ -z ${primary_root} || ${primary_root} == "${data_root}" ||
    ${data_root} == "${primary_root}"/* || ${exec_root} == "${primary_root}"/* ]]; then
    printf 'BLOCKED_CODE=NATIVE_LOAD_ROOT_OVERLAPS_PRIMARY\n' >&2
    exit 5
fi
primary_socket=$({ "${docker_bin}" context inspect --format '{{.Endpoints.docker.Host}}' 2>/dev/null || true; })
if [[ ${primary_socket} == *"${socket}"* || ${DOCKER_HOST:-} == *"${socket}"* ]]; then
    printf 'BLOCKED_CODE=NATIVE_LOAD_SOCKET_OVERLAPS_PRIMARY\n' >&2
    exit 6
fi

if ! command -v iptables-save >/dev/null 2>&1; then
    printf 'BLOCKED_CODE=PRIMARY_NETWORK_RULES_TOOL_MISSING\n' >&2
    exit 7
fi
iptables-save >"${before_rules}"
if ! "${docker_bin}" info >/dev/null 2>&1; then
    printf 'BLOCKED_CODE=PRIMARY_DOCKER_UNAVAILABLE\n' >&2
    exit 8
fi

version=$(${dockerd_bin} --version)
if [[ ${version} != *'Docker version 29.1.3'* ]]; then
    printf 'BLOCKED_CODE=DOCKERD_VERSION_MISMATCH\n%s\n' "${version}" >&2
    exit 9
fi

"${dockerd_bin}" \
    --host="unix://${socket}" \
    --data-root="${data_root}" \
    --exec-root="${exec_root}" \
    --pidfile="${pidfile}" \
    --containerd-namespace="${containerd_namespace}" \
    --containerd-plugins-namespace="${containerd_plugins_namespace}" \
    --iptables=false \
    --bridge=none \
    --ip-forward=false \
    --ip-masq=false \
    --userland-proxy=false \
    --log-level=error \
    >"${log_file}" 2>&1 &
daemon_pid=$!

ready=0
for _ in $(seq 1 30); do
    if "${docker_bin}" --host="unix://${socket}" info >/dev/null 2>&1; then
        ready=1
        break
    fi
    if ! kill -0 "${daemon_pid}" 2>/dev/null; then
        break
    fi
    sleep 1
done
if [[ ${ready} -ne 1 ]]; then
    printf 'BLOCKED_CODE=ISOLATED_DAEMON_START_FAILED\n' >&2
    sed -n '1,120p' "${log_file}" >&2 || true
    exit 10
fi

daemon_version=$("${docker_bin}" --host="unix://${socket}" version --format '{{.Server.Version}}')
if [[ ${daemon_version} != 29.1.3 ]]; then
    printf 'BLOCKED_CODE=ISOLATED_DAEMON_VERSION_MISMATCH\n' >&2
    exit 11
fi
cmdline=$(tr '\0' ' ' <"/proc/${daemon_pid}/cmdline")
for required in \
    "--iptables=false" \
    "--bridge=none" \
    "--ip-forward=false" \
    "--ip-masq=false" \
    "--userland-proxy=false" \
    "--host=unix://${socket}" \
    "--data-root=${data_root}" \
    "--exec-root=${exec_root}" \
    "--pidfile=${pidfile}" \
    "--containerd-namespace=${containerd_namespace}" \
    "--containerd-plugins-namespace=${containerd_plugins_namespace}"; do
    if [[ ${cmdline} != *"${required}"* ]]; then
        printf 'BLOCKED_CODE=ISOLATED_DAEMON_ARGUMENT_MISSING\n%s\n' "${required}" >&2
        exit 12
    fi
done

kill -TERM "${daemon_pid}"
wait "${daemon_pid}" 2>/dev/null || true
daemon_pid=''
for _ in $(seq 1 10); do
    if [[ ! -e ${socket} && ! -e ${pidfile} ]]; then
        break
    fi
    sleep 1
done
if [[ -e ${socket} || -e ${pidfile} ]]; then
    printf 'BLOCKED_CODE=ISOLATED_DAEMON_NOT_STOPPED\n' >&2
    exit 13
fi

iptables-save >"${after_rules}"
if ! cmp -s -- "${before_rules}" "${after_rules}"; then
    printf 'BLOCKED_CODE=PRIMARY_NETWORK_RULES_CHANGED\n' >&2
    exit 14
fi
if ! "${docker_bin}" info >/dev/null 2>&1; then
    printf 'BLOCKED_CODE=PRIMARY_DOCKER_NOT_HEALTHY\n' >&2
    exit 15
fi

printf 'RESULT=PASS\n'
printf 'DOCKERD_VERSION=%s\n' "${daemon_version}"
printf 'NATIVE_LOAD_DOCKER_ARGS=--iptables=false --bridge=none --ip-forward=false --ip-masq=false --userland-proxy=false\n'
printf 'NATIVE_LOAD_ROOTS_ISOLATED=PASS\n'
printf 'NATIVE_LOAD_DAEMON_ARGUMENTS=PASS\n'
printf 'NATIVE_LOAD_DAEMON_STOPPED_BEFORE_COMPOSE=YES\n'
printf 'PRIMARY_DOCKER_NETWORK_RULES=PASS\n'
printf 'PRIMARY_DOCKER_HEALTH=PASS\n'

#!/bin/bash
# (c) 2020 Mark de Bruijn <mrdebruijn@gmail.com>
# Deploy a cloud image to a libvirt-managed hypervisor

VER="1.11.0 (20261202)"

set -euo pipefail

# shellcheck disable=SC2046
SCRIPTHOME="$(dirname "$(dirname "$(realpath "$0")")")"

# Ensure LVTEMPLATES is always set before it is used
LVTEMPLATES="${SCRIPTHOME}/templates"

# -------------------------------------------------------------------------
# Clean-up of temporary files and half-imported volumes, on any exit
# -------------------------------------------------------------------------
TMP_DIR=""
META_DATA_FILE=""
PARTIAL_VOLUME=""

cleanup() {
    if [[ -n "${PARTIAL_VOLUME}" ]]; then
        echo "Removing incomplete volume '${PARTIAL_VOLUME}'..." >&2
        virsh vol-delete --pool "${VMPOOL}" --vol "${PARTIAL_VOLUME}" >/dev/null 2>&1 || true
    fi
    if [[ -n "${TMP_DIR}" ]]; then
        rm -rf "${TMP_DIR}"
    fi
    if [[ -n "${META_DATA_FILE}" ]]; then
        rm -f "${META_DATA_FILE}"
    fi
}
trap cleanup EXIT

die() {
    echo "Error: $*" >&2
    exit 1
}

# -------------------------------------------------------------------------
# Load config from .ini, then apply defaults for anything it left unset
# -------------------------------------------------------------------------
if [[ -n "${LAUNCH_VM_INI:-}" ]]; then
    [[ -r "${LAUNCH_VM_INI}" ]] || die "LAUNCH_VM_INI='${LAUNCH_VM_INI}' is not a readable file."
    echo "Using custom launch-vm.ini: ${LAUNCH_VM_INI}"
    # shellcheck source=/dev/null
    source "${LAUNCH_VM_INI}"
elif [[ -e "${LVTEMPLATES}/launch-vm.ini" ]]; then
    # shellcheck source=/dev/null
    source "${LVTEMPLATES}/launch-vm.ini"
fi

NETWORK="${NETWORK:-default}"
DOMAIN="${DOMAIN:-lan}"
VCPUS="${VCPUS:-2}"
VMEM="${VMEM:-2048}"
VMPOOL="${VMPOOL:-vm-pool}"
# Minutes to wait for cloud-init to power the VM off before giving up.
WAIT_MINUTES="${WAIT_MINUTES:-20}"

# Use the system libvirt instance unless told otherwise; a non-root user would
# otherwise get qemu:///session, which has no 'default' network or shared pool.
export LIBVIRT_DEFAULT_URI="${LIBVIRT_DEFAULT_URI:-qemu:///system}"

function usage() {
    echo "Usage: $(basename "$0") [options]"
    echo "Deploy a cloud image to a libvirt-managed hypervisor."
    echo
    echo "Options:"
    echo "  -d DISTRIB   Distribution name (e.g. 'ubuntu22.04')"
    echo "  -n NAME      VM name (lower-case letters, digits and '-', max 63 chars)"
    echo "  -c VCPUS     Number of CPUs (default: ${VCPUS})"
    echo "  -m MEM       Memory in MB (default: ${VMEM})"
    echo "  -s SIZE      Resize the root disk to SIZE GB (default: the cloud image's"
    echo "               own size, often only 2-4 GB)"
    echo "  -a SIZE      Create an additional virtio disk of SIZE GB (optional)"
    echo "  -N NETWORK   Attach a secondary virtio NIC to libvirt network NETWORK (optional)"
    echo "  -S           Leave the VM shut off after cloud-init (default: restart it)"
    echo "  -f           Force a fresh download if the base volume already exists"
    echo "  -r           Recreate: destroy an existing VM and its volumes, then rebuild"
    echo "  -v           Show version and exit"
    echo
    exit 1
}

# -------------------------------------------------------------------------
# Parse arguments. Every option variable is reset first so that values
# exported in the calling environment cannot leak into the build.
# -------------------------------------------------------------------------
optstring="d:n:c:m:s:a:N:Sfrvh"

DISTRIBUTION=""
VMNAME=""
SIZE=""
EXTRA_SIZE=""
SECONDARY_NETWORK=""
EXTRAVOL=""
VMVOL=""
NOREBOOT=""
FETCH=""
RECREATE=""

while getopts "${optstring}" arg; do
    case ${arg} in
        d) DISTRIBUTION="${OPTARG}" ;;
        n) VMNAME="${OPTARG}" ;;
        c) VCPUS="${OPTARG}" ;;
        m) VMEM="${OPTARG}" ;;
        s) SIZE="${OPTARG}" ;;
        a) EXTRA_SIZE="${OPTARG}" ;;
        N) SECONDARY_NETWORK="${OPTARG}" ;;
        S) NOREBOOT='true' ;;
        f) FETCH='true' ;;
        r) RECREATE='true' ;;
        v)
            echo "$(basename "$0") version: ${VER}"
            exit 0
            ;;
        *) usage ;;
    esac
done

if [[ -z "${VMNAME}" || -z "${DISTRIBUTION}" ]]; then
    usage
fi

# -------------------------------------------------------------------------
# Validate input before anything touches storage
# -------------------------------------------------------------------------
is-positive-int() {
    [[ "$1" =~ ^[0-9]+$ && "$1" -gt 0 ]]
}

[[ "${VMNAME}" =~ ^[a-z0-9][a-z0-9-]{0,62}$ ]] \
    || die "VM name '${VMNAME}' is not a valid hostname (use a-z, 0-9 and '-', max 63 chars)."
[[ "${DISTRIBUTION}" =~ ^[A-Za-z0-9._-]+$ ]] || die "Invalid distribution name '${DISTRIBUTION}'."
is-positive-int "${VCPUS}" || die "CPU count must be a positive integer, got '${VCPUS}'."
is-positive-int "${VMEM}" || die "Memory must be a positive integer number of MB, got '${VMEM}'."
is-positive-int "${WAIT_MINUTES}" || die "WAIT_MINUTES must be a positive integer, got '${WAIT_MINUTES}'."
if [[ -n "${SIZE}" ]]; then
    is-positive-int "${SIZE}" || die "Disk size must be a positive integer number of GB, got '${SIZE}'."
fi
if [[ -n "${EXTRA_SIZE}" ]]; then
    is-positive-int "${EXTRA_SIZE}" \
        || die "Additional disk size must be a positive integer number of GB, got '${EXTRA_SIZE}'."
fi

# -------------------------------------------------------------------------
# Load distribution-specific .ini
# -------------------------------------------------------------------------
if [[ -e "${LVTEMPLATES}/${DISTRIBUTION}.ini" ]]; then
    URL="" SOURCE="" OSVARIANT="" CONSOLE=""
    # shellcheck source=/dev/null
    source "${LVTEMPLATES}/${DISTRIBUTION}.ini"
else
    die "Distribution template '${DISTRIBUTION}.ini' not found in ${LVTEMPLATES}"
fi

for var in URL SOURCE OSVARIANT; do
    [[ -n "${!var}" ]] || die "${var} is not set in ${LVTEMPLATES}/${DISTRIBUTION}.ini"
done

CLOUD_CONFIG_FILE="${CLOUD_CONFIG:-${LVTEMPLATES}/cloud-config.yml}"
[[ -f "${CLOUD_CONFIG_FILE}" ]] || die "Cloud-init config file '${CLOUD_CONFIG_FILE}' not found."
if ! grep -q '^power_state:' "${CLOUD_CONFIG_FILE}"; then
    echo "Warning: '${CLOUD_CONFIG_FILE}' has no 'power_state' section. The VM will not" >&2
    echo "         power itself off, so this run will wait ${WAIT_MINUTES} minutes and fail." >&2
fi

# -------------------------------------------------------------------------
# Utility / Validation
# -------------------------------------------------------------------------
verify-commands() {
    for cmd in virsh virt-install wget flock; do
        if ! command -v "${cmd}" >/dev/null 2>&1; then
            die "Missing command '${cmd}'. Please install and try again."
        fi
    done
}

verify-python() {
    VIRT_INSTALL_PYTHON="${VIRT_INSTALL_PYTHON:-/usr/bin/python3}"
    if ! "${VIRT_INSTALL_PYTHON}" -c 'import gi, libvirt' >/dev/null 2>&1; then
        echo "Error: '${VIRT_INSTALL_PYTHON}' cannot import the 'gi' and 'libvirt' modules" >&2
        echo "       that virt-install needs. Set VIRT_INSTALL_PYTHON to the system" >&2
        echo "       interpreter that has python3-gi and python3-libvirt installed." >&2
        exit 1
    fi
}

verify-pool() {
    if ! virsh pool-info "${VMPOOL}" >/dev/null 2>&1; then
        die "Storage pool '${VMPOOL}' not found on ${LIBVIRT_DEFAULT_URI}. Please create it or fix config."
    fi
}

verify-vm-not-exist() {
    if virsh dominfo --domain "${VMNAME}" >/dev/null 2>&1; then
        if [[ "${RECREATE}" == "true" ]]; then
            echo "Recreate: removing existing VM '${VMNAME}'..."
            virsh destroy --domain "${VMNAME}" >/dev/null 2>&1 || true
            virsh undefine --domain "${VMNAME}" --nvram >/dev/null 2>&1 \
                || virsh undefine --domain "${VMNAME}" >/dev/null 2>&1 || true
        else
            die "The VM '${VMNAME}' already exists."
        fi
    fi
}

volume-exists() {
    virsh vol-info --pool "${VMPOOL}" --vol "$1" >/dev/null 2>&1
}

delete-volume-if-exists() {
    local vol="$1"
    if volume-exists "${vol}"; then
        echo "Recreate: deleting volume '${vol}'..."
        virsh vol-delete --pool "${VMPOOL}" --vol "${vol}"
    fi
}

volume-capacity-bytes() {
    virsh vol-info --pool "${VMPOOL}" --vol "$1" --bytes | awk '/^Capacity:/ { print $2 }'
}

# -------------------------------------------------------------------------
# Import base image
# -------------------------------------------------------------------------
lock-base-image() {
    # Serialise imports of the same base image between concurrent runs.
    local lock_dir="/run/lock"
    [[ -d "${lock_dir}" && -w "${lock_dir}" ]] || lock_dir="${TMPDIR:-/tmp}"
    local lock_file="${lock_dir}/launch-vm-${VMPOOL}-${SOURCE}.lock"

    : >>"${lock_file}" 2>/dev/null || true
    exec {BASE_LOCK_FD}<"${lock_file}"
    if ! flock -n "${BASE_LOCK_FD}"; then
        echo "Waiting for another run to finish importing '${SOURCE}'..."
        flock "${BASE_LOCK_FD}"
    fi
}

unlock-base-image() {
    exec {BASE_LOCK_FD}<&-
}

import-base-volume() {
    lock-base-image

    if [[ "${FETCH}" == "true" ]] && volume-exists "${SOURCE}"; then
        echo "Deleting existing base image '${SOURCE}'..."
        virsh vol-delete --pool "${VMPOOL}" --vol "${SOURCE}"
    fi

    if volume-exists "${SOURCE}"; then
        echo "Base image '${SOURCE}' already exists. Skipping import."
        unlock-base-image
        return
    fi

    TMP_DIR="$(mktemp -d -t cloudimg-XXXXXX)"
    local downloaded="${TMP_DIR}/${SOURCE}"

    echo "Downloading cloud image to: ${downloaded}"
    if ! wget -O "${downloaded}" "${URL}"; then
        die "Download of '${URL}' failed."
    fi
    [[ -s "${downloaded}" ]] || die "Downloaded file '${downloaded}' is empty."

    echo "Creating volume '${SOURCE}' in pool '${VMPOOL}'..."
    virsh vol-create-as "${VMPOOL}" "${SOURCE}" 10G --format qcow2
    # Until the upload completes, the EXIT trap deletes the volume, so a failed
    # or interrupted upload never leaves a broken base image behind.
    PARTIAL_VOLUME="${SOURCE}"
    virsh vol-upload --pool "${VMPOOL}" --vol "${SOURCE}" "${downloaded}"
    PARTIAL_VOLUME=""

    rm -rf "${TMP_DIR}"
    TMP_DIR=""
    unlock-base-image
}

check-resize() {
    # Shrinking is not supported; refuse before cloning so nothing is left behind.
    if [[ -z "${SIZE}" ]]; then
        return
    fi
    local base_bytes
    base_bytes="$(volume-capacity-bytes "${SOURCE}")"
    if [[ -n "${base_bytes}" ]] && (( SIZE * 1024 * 1024 * 1024 < base_bytes )); then
        die "Disk size ${SIZE}G is smaller than the base image ($(( base_bytes / 1024 / 1024 / 1024 ))G+)."
    fi
}

clone-base() {
    VMVOL="vm-${VMNAME}.qcow2"

    if volume-exists "${VMVOL}"; then
        if [[ "${RECREATE}" == "true" ]]; then
            delete-volume-if-exists "${VMVOL}"
        else
            die "Volume '${VMVOL}' already exists. Use -r to recreate it."
        fi
    fi

    virsh vol-clone --pool "${VMPOOL}" --vol "${SOURCE}" --newname "${VMVOL}"
}

resize-clone() {
    if [[ -n "${SIZE}" ]]; then
        echo "Resizing volume '${VMVOL}' in pool '${VMPOOL}' to ${SIZE}G..."
        virsh vol-resize --pool "${VMPOOL}" --vol "${VMVOL}" "${SIZE}G"
    fi
}

create-extra-volume() {
    if [[ -z "${EXTRA_SIZE}" ]]; then
        return
    fi

    EXTRAVOL="vm-${VMNAME}-data.qcow2"

    if volume-exists "${EXTRAVOL}"; then
        if [[ "${RECREATE}" == "true" ]]; then
            delete-volume-if-exists "${EXTRAVOL}"
        else
            die "Volume '${EXTRAVOL}' already exists. Use -r to recreate it."
        fi
    fi

    echo "Creating additional volume '${EXTRAVOL}' in pool '${VMPOOL}' (${EXTRA_SIZE}G)..."
    virsh vol-create-as "${VMPOOL}" "${EXTRAVOL}" "${EXTRA_SIZE}G" --format qcow2
}

vm-setup() {
    META_DATA_FILE="$(mktemp -t meta-data-XXXXXX)"
    cat >"${META_DATA_FILE}" <<EOF
instance-id: iid-${VMNAME}
local-hostname: ${VMNAME}
EOF

    local console_arg=()
    if [[ -n "${CONSOLE}" ]]; then
        console_arg=(--console "${CONSOLE}")
    fi

    local extra_disk_arg=()
    if [[ -n "${EXTRAVOL}" ]]; then
        extra_disk_arg=(--disk "vol=${VMPOOL}/${EXTRAVOL},bus=virtio,format=qcow2")
    fi

    local secondary_network_arg=()
    if [[ -n "${SECONDARY_NETWORK}" ]]; then
        secondary_network_arg=(--network "network=${SECONDARY_NETWORK},model=virtio")
    fi

    local noreboot_arg=()
    if [[ "${NOREBOOT}" == "true" ]]; then
        noreboot_arg=(--noreboot)
    fi

    # virt-install boots the VM with the cloud-init ISO attached and waits for
    # cloud-init to power it off. It then restarts the VM without the ISO,
    # unless -S (--noreboot) was given.
    "${VIRT_INSTALL_PYTHON}" "$(command -v virt-install)" \
        --name "${VMNAME}" \
        --memory "${VMEM}" \
        --vcpus "${VCPUS}" \
        --cpu host-model \
        --disk "vol=${VMPOOL}/${VMVOL},bus=virtio,format=qcow2" \
        "${extra_disk_arg[@]}" \
        --os-variant "${OSVARIANT}" \
        --network "network=${NETWORK},model=virtio" \
        "${secondary_network_arg[@]}" \
        --virt-type kvm \
        --import \
        --cloud-init "user-data=${CLOUD_CONFIG_FILE},meta-data=${META_DATA_FILE}" \
        --wait "${WAIT_MINUTES}" \
        "${noreboot_arg[@]}" \
        --noautoconsole \
        "${console_arg[@]}" \
        --video none \
        --qemu-commandline="-smbios type=1,serial=ds=nocloud;h=${VMNAME}.${DOMAIN}"
}

# -------------------------------------------------------------------------
# Main Execution Flow
# -------------------------------------------------------------------------
echo "Using libvirt connection: ${LIBVIRT_DEFAULT_URI}"
verify-commands
verify-python
verify-pool
verify-vm-not-exist

import-base-volume
check-resize
clone-base
resize-clone
create-extra-volume
vm-setup

if [[ "${NOREBOOT}" == "true" ]]; then
    echo "VM '${VMNAME}' is shut off. Start it with: virsh start ${VMNAME}"
else
    echo "VM '${VMNAME}' has been restarted and is running."
fi

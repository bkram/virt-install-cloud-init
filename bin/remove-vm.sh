#!/bin/bash
# (c) 2020 Mark de Bruijn <mrdebruijn@gmail.com>
# Remove libvirt Domain and all of its attached storage
VER="1.2 (20261202)"

set -euo pipefail

export LIBVIRT_DEFAULT_URI="${LIBVIRT_DEFAULT_URI:-qemu:///system}"

function usage() {
    echo "Usage: $(basename "$0") -d domain" >&2
    echo 'Removes Domain and all of its attached storage' >&2
    echo '   -d     domain' >&2
    echo '   -v     show version' >&2
    exit 1
}

DOMAIN=""

while getopts "d:vh" arg; do
    case ${arg} in
        d)
            DOMAIN="${OPTARG}"
            ;;
        v)
            echo "$(basename "$0") version: ${VER}"
            exit 0
            ;;
        *)
            usage
            ;;
    esac
done

if [[ -z "${DOMAIN}" ]]; then
    usage
fi

if ! virsh dominfo --domain "${DOMAIN}" >/dev/null 2>&1; then
    echo "The Domain '${DOMAIN}' was not detected on ${LIBVIRT_DEFAULT_URI}" >&2
    exit 1
fi

state="$(virsh domstate --domain "${DOMAIN}" 2>/dev/null | tr -d '\r')"
case "${state}" in
    running | paused | "in shutdown" | blocked | pmsuspended)
        virsh destroy --domain "${DOMAIN}"
        ;;
esac
virsh undefine --domain "${DOMAIN}" --remove-all-storage

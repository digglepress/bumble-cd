#!/usr/bin/env bash
# Runs as root on the manager. Never modify or disable existing swap.

configure_manager_swap() (
    set -euo pipefail
    local root="$1" ram active configured available units candidate
    local swapfile="$root/swapfile" fstab="$root/etc/fstab"
    local systemd="$root/run/systemd/system"

    # Linux excludes reserved memory from MemTotal. A 1 GiB VM may report 952 MiB.
    ram=$(awk '$1 == "MemTotal:" && $3 == "kB" {print $2}' "$root/proc/meminfo")
    if ! [[ "$ram" =~ ^[1-9][0-9]*$ ]]; then
        echo "Cannot determine physical memory." >&2
        exit 1
    fi
    if (( ram < 896 * 1024 || ram > 1024 * 1024 )); then
        echo "outside the 1 GiB range"
        exit 0
    fi

    # Include partitions, zram and boot entries that are currently inactive.
    if [[ ! -f "$fstab" || -L "$fstab" || ! -r "$root/proc/swaps" ]]; then
        echo "Cannot safely check swap and /etc/fstab." >&2
        exit 1
    fi
    active=$(awk 'NR > 1 && NF {print $1; exit}' "$root/proc/swaps")
    configured=$(awk '!/^[[:space:]]*#/ && $3 == "swap" {print $1; exit}' "$fstab")
    if [[ -n "$active" || -n "$configured" ]]; then
        echo "existing swap preserved"
        exit 0
    fi
    if [[ -d "$systemd" ]]; then
        # Some systemd versions return an error for --type=swap with no matches.
        if ! units=$(systemctl list-unit-files --no-legend --no-pager | awk '$1 ~ /[.]swap$/ {print $1}'); then
            echo "Cannot check systemd swap units." >&2
            exit 1
        fi
        if [[ -n "$units" ]]; then
            echo "existing systemd swap configuration preserved"
            exit 0
        fi
    fi
    if [[ -e "$swapfile" || -L "$swapfile" ]]; then
        echo "/swapfile already exists. Leaving it untouched." >&2
        exit 1
    fi
    if ! command -v mkswap >/dev/null || ! command -v swapon >/dev/null; then
        echo "Install mkswap and swapon, then rerun the installer." >&2
        exit 1
    fi
    available=$(df -Pk "$root/" | awk 'NR == 2 {print $4}')
    if ! [[ "$available" =~ ^[0-9]+$ ]] || (( available < 2 * 1024 * 1024 )); then
        echo "Need 2 GiB free on / to allocate swap and leave 1 GiB free." >&2
        exit 1
    fi

    # Create exclusively and allocate every block. Sparse files cannot be swapped on.
    umask 077
    (set -C; : > "$swapfile")
    trap 'rm -f -- "$swapfile"' EXIT
    chmod 600 "$swapfile"
    if [[ $(stat -f -c %T "$root/") == btrfs ]]; then
        chattr +C "$swapfile"
    fi
    dd if=/dev/zero of="$swapfile" bs=1048576 count=1024 status=none
    mkswap "$swapfile" >/dev/null

    # Publish the boot entry only after the kernel accepts the file.
    candidate=$(mktemp "$fstab.XXXXXX")
    trap 'rm -f -- "$candidate" "$swapfile"' EXIT
    cp -a "$fstab" "$candidate"
    printf '\n/swapfile none swap sw,nofail 0 0\n' >> "$candidate"
    swapon "$swapfile"
    trap 'rm -f -- "$candidate"' EXIT
    if ! mv -f "$candidate" "$fstab"; then
        echo "Swap is active but /etc/fstab could not be updated." >&2
        exit 1
    fi
    trap - EXIT
    if [[ -d "$systemd" ]]; then
        systemctl daemon-reload
    fi
    echo "1 GiB enabled at /swapfile and saved in /etc/fstab"
)

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    configure_manager_swap ""
fi

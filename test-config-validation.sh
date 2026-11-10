#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
TOOL="$ROOT/mulios-kernel.py"
TMP="$(mktemp -d)"
trap 'rm -rf -- "$TMP"' EXIT

write_config() {
    local output="$1"
    shift
    {
        printf 'CONFIG_SECURITY_MSHIELD=y\n'
        printf 'CONFIG_LSM="landlock,lockdown,yama,mshield,integrity,bpf"\n'
        printf 'CONFIG_PCI=y\nCONFIG_USB=y\nCONFIG_NET=y\nCONFIG_BLOCK=y\n'
        printf 'CONFIG_SCSI=y\nCONFIG_DRM=y\nCONFIG_EXT4_FS=y\nCONFIG_BTRFS_FS=y\n'
        printf 'CONFIG_DRM_AMDGPU=m\nCONFIG_DRM_I915=m\nCONFIG_DRM_NOUVEAU=m\n'
        printf 'CONFIG_BT=m\nCONFIG_WLAN=y\nCONFIG_SND=m\nCONFIG_SATA_AHCI=y\n'
        printf 'CONFIG_NVME_CORE=m\nCONFIG_USB_STORAGE=m\nCONFIG_VFAT_FS=m\n'
        printf 'CONFIG_XFS_FS=m\nCONFIG_F2FS_FS=m\n'
        printf '# CONFIG_PROC_KCORE is not set\n'
        printf '%s\n' "$@"
    } > "$output"
}

write_config "$TMP/gen" 'CONFIG_MULIOS_GEN=y' 'CONFIG_HZ=300' 'CONFIG_CPU_FREQ_DEFAULT_GOV_SCHEDUTIL=y'
python3 "$TOOL" validate --config "$TMP/gen" --edition gen
write_config "$TMP/ai" 'CONFIG_MULIOS_AI=y' 'CONFIG_HZ=300' 'CONFIG_CPU_FREQ_DEFAULT_GOV_PERFORMANCE=y' 'CONFIG_NUMA=y' 'CONFIG_HUGETLBFS=y' 'CONFIG_TRANSPARENT_HUGEPAGE_MADVISE=y' 'CONFIG_HUGETLB_PAGE_OPTIMIZE_VMEMMAP_DEFAULT_ON=y' 'CONFIG_LOG_BUF_SHIFT=20' 'CONFIG_PRINTK_CALLER=y' 'CONFIG_DYNAMIC_DEBUG=y'
python3 "$TOOL" validate --config "$TMP/ai" --edition ai

write_config "$TMP/game-ai" 'CONFIG_MULIOS_GAME=y' 'CONFIG_MULIOS_AI=y'
if output="$(python3 "$TOOL" validate --config "$TMP/game-ai" 2>&1)"; then
    echo "ERROR: conflicting editions were accepted" >&2
    exit 1
fi
[[ "$output" == *'ERROR: Conflicting MuliOS Kernel.'* && "$output" == *'game, ai'* ]] || {
    echo "$output" >&2
    exit 1
}

write_config "$TMP/study-server" 'CONFIG_MULIOS_STU=y' 'CONFIG_MULIOS_SERV=y'
if output="$(python3 "$TOOL" validate --config "$TMP/study-server" 2>&1)"; then
    echo "ERROR: conflicting editions were accepted" >&2
    exit 1
fi
[[ "$output" == *'ERROR: Conflicting MuliOS Kernel.'* && "$output" == *'study, server'* ]] || {
    echo "$output" >&2
    exit 1
}

write_config "$TMP/none"
if output="$(python3 "$TOOL" validate --config "$TMP/none" 2>&1)"; then
    echo "ERROR: empty edition selection was accepted" >&2
    exit 1
fi
[[ "$output" == *'ERROR: No MuliOS kernel edition is selected.'* ]] || {
    echo "$output" >&2
    exit 1
}

echo "Edition validation cases A-E passed."

# Maintainer: MuliOS Developers

pkgbase=linux-mulios
pkgver=7.3.10.arch1
pkgrel=1
pkgdesc='MuliOS universal Linux'
url='https://github.com/MuliOS-dev/kernel'
arch=(
  x86_64
)
license=(GPL-2.0-only)
makedepends=(
  bc
  binutils
  cpio
  gettext
  glibc
  libelf
  libgcc
  openssl
  pahole
  perl
  python
  rust
  rust-bindgen
  rust-src
  tar
  xxhash
  xz
  zlib
  zstd

  # htmldocs
  graphviz
  imagemagick
  python-sphinx
  python-yaml
  texlive-latexextra
)
options=(
  !debug
  !strip
)
_srcname=linux-${pkgver%.*}
_srctag=v${pkgver%.*}-${pkgver##*.}
source=(
  https://cdn.kernel.org/pub/linux/kernel/v${pkgver%%.*}.x/${_srcname}.tar.{xz,sign}
  https://github.com/archlinux/linux/releases/download/$_srctag/linux-$_srctag.patch.zst{,.sig}
)
source_x86_64=(config.x86_64)
validpgpkeys=(
  ABAF11C65A2970B130ABE3C479BE3E4300411886  # Linus Torvalds
  647F28654894E3BD457199BE38DBBDC86092693E  # Greg Kroah-Hartman
  83BC8889351B5DEBBB68416EB8AC08600F108CDF  # Jan Alexander Steffens (heftig)
)
b2sums=('85a6e43a858680c26554ec38459a12e7d87baa6c0c2a8e91e3ea596ec0b5f763ef54812702cb25b5f46284c5060f5e3c927068c974d8fdf0c2ccac9b55033b68'
        'SKIP'
        'a3380946d2ac58f5c272a4599522505c74bdf5c0e5040bd485bf4d0affe111a5d31ff9dc19e35b7becda12e6b680e37b8d5f49b1642b358de8749c1c89b38aae'
        'SKIP'
)
b2sums_x86_64=('7965b808273751758f4a89c0a370e144d21111da829ebb8ea1c1a5041a59ce566bede6b1ac45535d826e1c71c4d1cbef94626d6d82235cb372507ad64467dc01')

# https://www.kernel.org/pub/linux/kernel/v7.x/sha256sums.asc
sha256sums=('42d0e97a7573f377b98f372b69a71c4e7551c9694937917134f076d4961030a1'
            'SKIP'
            '5ef4ab6dbfb48dcf58a43f61c560d94b2c6ad3358aa200bcadd90f9388141305'
            'SKIP'
)

export KBUILD_BUILD_HOST=archlinux
export KBUILD_BUILD_USER=$pkgbase
export KBUILD_BUILD_TIMESTAMP="$(date -Ru${SOURCE_DATE_EPOCH:+d @$SOURCE_DATE_EPOCH})"

prepare() {
  cd $_srcname

  echo "Setting MuliOS version..."

  local src
  for src in "${source[@]}"; do
    src="${src%%::*}"
    src="${src##*/}"
    src="${src%.zst}"
    [[ $src = *.patch ]] || continue
    echo "Applying patch $src..."
    patch -Np1 < "../$src"
  done

  echo "Removing Arch EXTRAVERSION..."
  sed -i 's/^EXTRAVERSION =.*/EXTRAVERSION =/' Makefile

  echo "Setting config..."
  local mulios_tool="$startdir/mulios-kernel.py"
  [[ -f "$mulios_tool" ]] || { echo "Error: missing MuliOS kernel tooling" >&2; return 1; }
  local config_source="${MULIOS_CONFIG:-../config.$CARCH}"
  [[ -f "$config_source" ]] || { echo "Error: kernel config not found: $config_source" >&2; return 1; }
  cp "$config_source" .config
  python3 "$mulios_tool" configure --config .config
  python3 "$mulios_tool" install --kernel-src "$PWD" --kconfig "$startdir/Kconfig.mulios"

  echo "Integrating MShield..."
  local mshield_src="$startdir/mshield"
  [[ -d "$mshield_src" ]] || mshield_src="$startdir/vendor/mshield"
  local mshield_policy="$mshield_src/policies/default.conf"
  [[ -f "$mshield_src/tools/integrate_kernel.py" ]] || {
    echo "Error: pinned MShield source is missing or incomplete" >&2
    return 1
  }
  local mshield_scope mshield_read_scope
  mshield_scope="$(python3 "$mshield_src/tools/mshield_policy.py" scope "$mshield_policy")"
  mshield_read_scope="$(python3 "$mshield_src/tools/mshield_policy.py" read-scope "$mshield_policy")"
  python3 "$mshield_src/tools/integrate_kernel.py" install \
    --kernel-src "$PWD" --repo-root "$mshield_src" \
    --scope "$mshield_scope" --read-scope "$mshield_read_scope"
  python3 "$mshield_src/tools/integrate_kernel.py" configure --config .config
  python3 "$mulios_tool" validate --config .config
  make olddefconfig
  # Sync generated config before deriving KERNELRELEASE from it.
  make syncconfig
  python3 "$mshield_src/tools/integrate_kernel.py" configure --config .config
  python3 "$mulios_tool" validate --config .config

  grep -q '^CONFIG_SECURITY=y$' .config || {
    echo "Error: CONFIG_SECURITY is not enabled" >&2
    return 1
  }
  grep -q '^CONFIG_SECURITY_MSHIELD=y$' .config || {
    echo "Error: CONFIG_SECURITY_MSHIELD is not enabled" >&2
    return 1
  }
  grep -q '^CONFIG_LSM=".*mshield' .config || {
    echo "Error: mshield is missing from CONFIG_LSM" >&2
    return 1
  }
  grep -q '^# CONFIG_PROC_KCORE is not set$' .config || {
    echo "Error: /proc/kcore must be disabled in MuliOS kernels" >&2
    return 1
  }
  diff -u "$config_source" .config || :

  make -s kernelrelease > version
  if [[ "$(<version)" != "${pkgver%.*}-MULIOS" ]]; then
    echo "Error: kernel release $(<version) is not the MuliOS universal release" >&2
    return 1
  fi
  echo "Prepared $pkgbase version $(<version)"
}

build() {
  cd $_srcname

  make all
}

_package() {
  pkgdesc="The $pkgdesc kernel and modules"
  depends=(
    coreutils
    initramfs
    kmod
    "$pkgbase-headers"
  )
  optdepends=(
    'linux-firmware: firmware images needed for some devices'
    'scx-scheds: to use sched-ext schedulers'
    'wireless-regdb: to set the correct wireless channels of your country'
  )
  provides=(
    KSMBD-MODULE
    NTSYNC-MODULE
    VIRTUALBOX-GUEST-MODULES
    WIREGUARD-MODULE
  )
  conflicts=(
    # Transition installed legacy editions; this recipe builds only one package.
    linux-mulios-gen
    linux-mulios-gam
    linux-mulios-code
    linux-mulios-ai
    linux-mulios-stu
    linux-mulios-prv
    linux-mulios-serv
  )
  replaces=(
    # Transition installed legacy editions; this recipe builds only one package.
    linux-mulios-gen
    linux-mulios-gam
    linux-mulios-code
    linux-mulios-ai
    linux-mulios-stu
    linux-mulios-prv
    linux-mulios-serv
    virtualbox-guest-modules-arch
    wireguard-arch
  )

  cd $_srcname
  local modulesdir="$pkgdir/usr/lib/modules/$(<version)"

  echo "Installing boot image..."
  # systemd expects to find the kernel here to allow hibernation
  # https://github.com/systemd/systemd/commit/edda44605f06a41fb86b7ab8128dcf99161d2344
  install -Dm644 "$(make -s image_name)" "$modulesdir/vmlinuz"

  # Used by mkinitcpio to name the kernel
  echo "$pkgbase" | install -Dm644 /dev/stdin "$modulesdir/pkgbase"
  install -Dm644 <(printf 'mulios_release=%s\nupstream_linux=%s\npackage_version=%s\nprofile=universal\n' "$(<version)" "${pkgver%.*}" "$pkgver") \
    "$pkgdir/usr/share/mulios-kernels/$pkgbase.release"

  echo "Installing modules..."
  ZSTD_CLEVEL=19 make INSTALL_MOD_PATH="$pkgdir/usr" INSTALL_MOD_STRIP=1 \
    DEPMOD=/usr/bin/depmod modules_install

  # remove build link
  rm -f -- "$modulesdir/build"
}

_package-headers() {
  pkgdesc="Headers and scripts for building modules for the $pkgdesc kernel"
  depends=(
    binutils
    glibc
    libelf
    libgcc
    openssl
    pahole
    xxhash
    zlib
    zstd
  )
  provides=(LINUX-HEADERS)
  conflicts=(
    # Transition installed legacy edition header packages.
    linux-mulios-gen-headers
    linux-mulios-gam-headers
    linux-mulios-code-headers
    linux-mulios-ai-headers
    linux-mulios-stu-headers
    linux-mulios-prv-headers
    linux-mulios-serv-headers
  )
  replaces=(
    # Transition installed legacy edition header packages.
    linux-mulios-gen-headers
    linux-mulios-gam-headers
    linux-mulios-code-headers
    linux-mulios-ai-headers
    linux-mulios-stu-headers
    linux-mulios-prv-headers
    linux-mulios-serv-headers
  )

  cd $_srcname
  local builddir="$pkgdir/usr/lib/modules/$(<version)/build"

  local karch
  case $CARCH in
    x86_64) karch=x86 ;;
    *) echo "Unknown CARCH $CARCH"; exit 1 ;;
  esac

  echo "Installing build files..."
  install -Dt "$builddir" -m644 .config Makefile Module.symvers System.map \
    version vmlinux
  install -Dt "$builddir/kernel" -m644 kernel/Makefile
  install -Dt "$builddir/arch/$karch" -m644 arch/$karch/Makefile
  cp -t "$builddir" -a scripts
  ln -srt "$builddir" "$builddir/scripts/gdb/vmlinux-gdb.py"

  if [[ $(scripts/config -s CONFIG_HAVE_STACK_VALIDATION) = y ]]; then
    install -Dt "$builddir/tools/objtool" tools/objtool/objtool
  fi

  if [[ $(scripts/config -s CONFIG_DEBUG_INFO_BTF_MODULES) = y ]]; then
    install -Dt "$builddir/tools/bpf/resolve_btfids" tools/bpf/resolve_btfids/resolve_btfids
  fi

  echo "Installing headers..."
  cp -t "$builddir" -a include
  cp -t "$builddir/arch/$karch" -a arch/$karch/include
  install -Dt "$builddir/arch/$karch/kernel" -m644 arch/$karch/kernel/asm-offsets.s

  install -Dt "$builddir/drivers/md" -m644 drivers/md/*.h
  install -Dt "$builddir/net/mac80211" -m644 net/mac80211/*.h

  # https://bugs.archlinux.org/task/13146
  install -Dt "$builddir/drivers/media/i2c" -m644 drivers/media/i2c/msp3400-driver.h

  # https://bugs.archlinux.org/task/20402
  install -Dt "$builddir/drivers/media/usb/dvb-usb" -m644 drivers/media/usb/dvb-usb/*.h
  install -Dt "$builddir/drivers/media/dvb-frontends" -m644 drivers/media/dvb-frontends/*.h
  install -Dt "$builddir/drivers/media/tuners" -m644 drivers/media/tuners/*.h

  # https://bugs.archlinux.org/task/71392
  install -Dt "$builddir/drivers/iio/common/hid-sensors" -m644 drivers/iio/common/hid-sensors/*.h

  echo "Installing KConfig files..."
  find . -name 'Kconfig*' -exec install -Dm644 {} "$builddir/{}" \;

  if [[ $(scripts/config -s CONFIG_RUST) = y ]]; then
    echo "Installing Rust files..."
    install -Dt "$builddir/rust" -m644 rust/*.rmeta
    install -Dt "$builddir/rust" rust/*.so
  fi

  echo "Installing unstripped VDSO..."
  make INSTALL_MOD_PATH="$pkgdir/usr" vdso_install \
    link=  # Suppress build-id symlinks

  echo "Removing unneeded architectures..."
  local arch
  for arch in "$builddir"/arch/*/; do
    [[ $arch = */$karch/ ]] && continue
    echo "Removing $(basename "$arch")"
    rm -r "$arch"
  done

  echo "Removing documentation..."
  rm -r "$builddir/Documentation"

  echo "Removing broken symlinks..."
  find -L "$builddir" -type l -printf 'Removing %P\n' -delete

  echo "Removing loose objects..."
  find "$builddir" -type f -name '*.o' -printf 'Removing %P\n' -delete

  echo "Stripping build tools..."
  local file
  while read -rd '' file; do
    case "$(file -Sib "$file")" in
      application/x-sharedlib\;*)      # Libraries (.so)
        strip -v $STRIP_SHARED "$file" ;;
      application/x-archive\;*)        # Libraries (.a)
        strip -v $STRIP_STATIC "$file" ;;
      application/x-executable\;*)     # Binaries
        strip -v $STRIP_BINARIES "$file" ;;
      application/x-pie-executable\;*) # Relocatable binaries
        strip -v $STRIP_SHARED "$file" ;;
    esac
  done < <(find "$builddir" -type f -perm -u+x ! -name vmlinux -print0)

  echo "Stripping vmlinux..."
  strip -v $STRIP_STATIC "$builddir/vmlinux"

  echo "Adding symlink..."
  mkdir -p "$pkgdir/usr/src"
  ln -sr "$builddir" "$pkgdir/usr/src/$pkgbase"
}

_package-profiles() {
  pkgdesc="Runtime workload profiles for the MuliOS universal kernel"
  depends=(python systemd)
  install -Dm755 "$startdir/mulios-profile.py" "$pkgdir/usr/bin/mulios-profile"
  install -Dm755 "$startdir/mulios-benchmark.py" "$pkgdir/usr/bin/mulios-benchmark"
  install -Dm644 "$startdir/profile-schema.json" \
    "$pkgdir/usr/share/mulios-profile/profile-schema.json"
  install -Dm644 "$startdir/systemd/mulios-profile.service" \
    "$pkgdir/usr/lib/systemd/system/mulios-profile.service"
  install -Dm644 "$startdir/gamemode/gamemode.ini" \
    "$pkgdir/usr/share/gamemode/gamemode.ini"
  install -Dm755 "$startdir/gamemode/mulios-gamemode-hook" \
    "$pkgdir/usr/lib/mulios/gamemode-hook"

  # Ship one universal build recipe for the optional Settings rebuild workflow.
  local builder="$pkgdir/usr/share/mulios-kernel-builder"
  install -d "$builder/vendor/mshield" "$builder/systemd" "$builder/gamemode"
  install -m644 "$startdir/PKGBUILD" "$builder/PKGBUILD"
  install -m644 "$startdir/Kconfig.mulios" "$builder/Kconfig.mulios"
  install -m644 "$startdir/config.x86_64" "$builder/config.x86_64"
  install -m644 "$startdir/mulios-kernel.py" "$builder/mulios-kernel.py"
  install -m644 "$startdir/mulios-profile.py" "$builder/mulios-profile.py"
  install -m644 "$startdir/mulios-benchmark.py" "$builder/mulios-benchmark.py"
  install -m644 "$startdir/profile-schema.json" "$builder/profile-schema.json"
  install -m644 "$startdir/systemd/mulios-profile.service" "$builder/systemd/mulios-profile.service"
  install -m644 "$startdir/gamemode/gamemode.ini" "$builder/gamemode/gamemode.ini"
  install -m755 "$startdir/gamemode/mulios-gamemode-hook" "$builder/gamemode/mulios-gamemode-hook"
  cp -a "$startdir/vendor/mshield/." "$builder/vendor/mshield/"
}

pkgname=(
  "$pkgbase"
  "$pkgbase-headers"
  "$pkgbase-profiles"
)
for _p in "${pkgname[@]}"; do
  eval "package_$_p() {
    $(declare -f "_package${_p#$pkgbase}")
    _package${_p#$pkgbase}
  }"
done

# vim:set ts=8 sts=2 sw=2 et:

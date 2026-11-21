#!/bin/sh
# Runs in a disposable container started from the pinned guacd stock image.
set -eu
set -o pipefail

export LC_ALL=C
stock=/opt/guacamole
output=/tmp/fe010-candidate
mkdir -p /tmp/fe010-source "$output/artifacts/freerdp2" "$output/evidence"
cd /tmp/fe010-source
tar -xf /compile-input/source.lf.tar
(cd /compile-input && sha256sum source.lf.tar shared-drive.patch compile.sh) \
    > "$output/evidence/input-sha256.txt"
git_apply_patch=/compile-input/shared-drive.patch

# Alpine signs these packages. The stock image supplies the FreeRDP SDK,
# including its headers, pkg-config manifests and link libraries.
printf '%s\n' \
    https://mirrors.aliyun.com/alpine/v3.18/main \
    https://mirrors.aliyun.com/alpine/v3.18/community > /tmp/fe010-repositories
timeout 280 apk --repositories-file /tmp/fe010-repositories add --no-cache \
    autoconf=2.71-r2 automake=1.16.5-r2 binutils=2.40-r8 cairo-dev=1.17.8-r1 \
    gcc=12.2.1_git20220924-r10 git=2.40.4-r0 libjpeg-turbo-dev=2.1.5.1-r3 \
    libpng-dev=1.6.44-r0 libtool=2.4.7-r2 libwebp-dev=1.3.2-r0 make=4.4.1-r1 \
    musl-dev=1.2.4-r3 openssl1.1-compat-dev=1.1.1u-r1 pango-dev=1.50.14-r1 \
    pkgconf=1.9.5-r0 util-linux-dev=2.38.1-r8 > /tmp/fe010-apk.log 2>&1 \
    || { tail -55 /tmp/fe010-apk.log; exit 11; }
apk --repositories-file /tmp/fe010-repositories info -v | sort \
    > "$output/evidence/build-packages.txt"

export PKG_CONFIG_PATH="$stock/lib/pkgconfig"
export CFLAGS="-I$stock/include"
export CPPFLAGS="-Wno-error=deprecated-declarations"
export LDFLAGS="-L$stock/lib -Wl,-z,stack-size=8388608"
for package in freerdp2 freerdp-client2 winpr2; do
    version=$(pkg-config --modversion "$package")
    test "$version" = 2.11.7
    test "$(pkg-config --variable=libdir "$package")" = "$stock/lib"
    printf '%s=%s\n' "$package" "$version"
done | tee "$output/evidence/pkg-config.txt"
case "$(pkg-config --modversion openssl)" in
    1.1.*) ;;
    *) printf 'Unexpected OpenSSL build ABI\n' >&2; exit 15 ;;
esac
(
    cd "$stock/lib"
    sha256sum libfreerdp2.so.2.11.7 libfreerdp-client2.so.2.11.7 libwinpr2.so.2.11.7
) | tee "$output/evidence/freerdp-runtime-sha256.txt"

git apply --check "$git_apply_patch"
git apply "$git_apply_patch"
timeout 120 autoreconf -fi > /tmp/fe010-autoreconf.log 2>&1 \
    || { tail -70 /tmp/fe010-autoreconf.log; exit 12; }
timeout 120 ./configure --prefix="$stock" --disable-guaclog --disable-guacenc \
    --disable-kubernetes --without-vnc --without-telnet --without-websockets \
    > /tmp/fe010-configure.log 2>&1 || { tail -100 /tmp/fe010-configure.log; exit 13; }
grep -E 'RDP +\.|SSH +\.|FreeRDP plugins|libssh2 +\.|libssl +\.' /tmp/fe010-configure.log \
    | tee "$output/evidence/configure-summary.txt"
grep -Eq 'RDP +\.+ yes' /tmp/fe010-configure.log
grep -Eq 'SSH +\.+ yes' /tmp/fe010-configure.log
timeout 300 make -j2 > /tmp/fe010-make.log 2>&1 \
    || { tail -100 /tmp/fe010-make.log; exit 14; }

build=src/protocols/rdp/.libs
install -m755 "$build/libguac-client-rdp.so.0.0.0" "$output/artifacts/libguac-client-rdp.so.0.0.0"
install -m755 "$build/libguac-common-svc-client.so" \
    "$output/artifacts/freerdp2/libguac-common-svc-client.so"
install -m755 "$build/libguacai-client.so" "$output/artifacts/freerdp2/libguacai-client.so"
strings "$output/artifacts/libguac-client-rdp.so.0.0.0" | grep -Fx remoteops-shared-drive

elf_requirements() {
    readelf --wide -d "$1" \
        | awk '$2 == "(NEEDED)" || $2 == "(SONAME)" {print $2, $NF}' | sort -u
}

elf_exports() {
    readelf --wide --dyn-syms "$1" \
        | awk '$5 ~ /^(GLOBAL|WEAK)$/ && $7 != "UND" && $8 != "" {print $8}' | sort -u
}

for file in libguac-client-rdp.so.0.0.0 \
    freerdp2/libguac-common-svc-client.so freerdp2/libguacai-client.so; do
    elf_requirements "$stock/lib/$file" > /tmp/fe010-stock-needed
    elf_requirements "$output/artifacts/$file" > /tmp/fe010-candidate-needed
    diff -u /tmp/fe010-stock-needed /tmp/fe010-candidate-needed
    elf_exports "$stock/lib/$file" > /tmp/fe010-stock-exports
    elf_exports "$output/artifacts/$file" > /tmp/fe010-candidate-exports
    comm -23 /tmp/fe010-stock-exports /tmp/fe010-candidate-exports > /tmp/fe010-missing-exports
    if test -s /tmp/fe010-missing-exports; then
        cat /tmp/fe010-missing-exports
        exit 17
    fi
    printf '%s compatible\n' "$file"
    cat /tmp/fe010-candidate-needed
done | tee "$output/evidence/elf-compatibility.txt"
(
    cd "$output/artifacts"
    sha256sum libguac-client-rdp.so.0.0.0 \
        freerdp2/libguac-common-svc-client.so freerdp2/libguacai-client.so
) | tee "$output/evidence/patched-artifacts-sha256.txt"

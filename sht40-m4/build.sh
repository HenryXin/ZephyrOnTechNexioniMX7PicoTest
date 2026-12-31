#!/bin/sh
# Build the SHT40 M4 firmware and the matching Linux device tree.
#
#   ./build.sh            build into out/
#   ./build.sh --deploy   build and copy to /srv/tftp
#   ./build.sh --simulate build firmware that publishes simulated readings

set -e

HERE=$(cd "$(dirname "$0")" && pwd)
TOP=$(dirname "$HERE")
OUT=$HERE/out

ZEPHYR_WS=${ZEPHYR_WS:-$HOME/zephyrproject}
export ZEPHYR_BASE=${ZEPHYR_BASE:-$ZEPHYR_WS/zephyr}
export ZEPHYR_SDK_INSTALL_DIR=${ZEPHYR_SDK_INSTALL_DIR:-$HOME/zephyr-sdk-1.0.1}
export ZEPHYR_TOOLCHAIN_VARIANT=zephyr
PATH=$PATH:$HOME/miniconda3/bin

KSHARED=$TOP/build-wayland-pico-imx7cd/tmp/work-shared/pico-imx7
KSRC=$KSHARED/kernel-source
DTSDIR=$KSRC/arch/arm/boot/dts/nxp/imx
PATCH=$TOP/sources/meta-tn-imx-bsp/recipes-kernel/linux/file/0002-arm-dts-pico-imx7-m4-sht40-i2c2.patch

FW=zephyr-pico-imx7-m4.bin
DTB=imx7d-pico-pi-qca-m4.dtb
TFTP=${TFTP:-/srv/tftp}

deploy=0
simulate=n
for arg in "$@"; do
	case $arg in
	--deploy) deploy=1 ;;
	--simulate) simulate=y ;;
	*) echo "usage: $0 [--deploy] [--simulate]" >&2; exit 2 ;;
	esac
done

mkdir -p "$OUT"

(cd "$ZEPHYR_WS" && west build -p auto -b pico_pi/mcimx7d/m4 -d "$OUT/zephyr" \
	"$HERE/firmware" -- -DCONFIG_APP_SIMULATE=$simulate)
cp "$OUT/zephyr/zephyr/zephyr.bin" "$OUT/$FW"

# Compile the device tree outside the Yocto kernel tree.
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cp "$DTSDIR/imx7d-pico-pi-qca-m4.dts" "$tmp/"
if ! grep -q 'sht40-shm' "$tmp/imx7d-pico-pi-qca-m4.dts"; then
	patch -s "$tmp/imx7d-pico-pi-qca-m4.dts" "$PATCH"
fi
cpp -nostdinc -I "$DTSDIR" -I "$KSRC/include" -I "$KSRC/scripts/dtc/include-prefixes" \
	-undef -D__DTS__ -x assembler-with-cpp "$tmp/imx7d-pico-pi-qca-m4.dts" -o "$tmp/dt.pre"
DTC=$KSHARED/kernel-build-artifacts/scripts/dtc/dtc
[ -x "$DTC" ] || DTC=dtc
"$DTC" -q -O dtb -o "$OUT/$DTB" -b 0 "$tmp/dt.pre"

echo "Built $OUT/$FW and $OUT/$DTB"

if [ $deploy = 1 ]; then
	mkdir -p "$HERE/backup"
	for f in $FW $DTB; do
		if [ -f "$TFTP/$f" ] && [ ! -f "$HERE/backup/$f" ]; then
			cp "$TFTP/$f" "$HERE/backup/$f"
		fi
		cp "$OUT/$f" "$TFTP/$f"
		chmod a+r "$TFTP/$f"
		echo "Deployed $TFTP/$f"
	done
fi

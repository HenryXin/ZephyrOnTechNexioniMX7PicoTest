# SHT40 on the PICO-PI-IMX7 Cortex-M4

A Zephyr application on the i.MX7D Cortex-M4 reads an SHT40 temperature and humidity sensor once per second. It writes each reading to shared memory, and a Linux program on the Cortex-A7 displays it.

```text
SHT40 --I2C2--> Cortex-M4 (Zephyr) --shared memory in TCMU--> Cortex-A7 (Linux) --> display
```

## Wiring

Use the second I2C bus on the 40-pin header **JP8** (J8 in the schematic). The signals are 3.3 V.

| SHT40 module | JP8 pin | Signal | i.MX7D pad (ball) |
|---|---|---|---|
| VIN / VCC | JP8_17 | 3.3 V | |
| GND | JP8_25 | Ground | |
| SDA | JP8_27 | I2C2 SDA | UART2_TX_DATA (L6) |
| SCL | JP8_28 | I2C2 SCL | UART2_RX_DATA (L5) |

- JP8_27 and JP8_28 sit side by side across the header, right after the GND and SPI chip-select pair on pins 25 and 26.
- Power the sensor from 3.3 V. JP8_2 and JP8_4 carry 5 V.
- Wire by the labels on your module, because pin order varies between breakout boards.
- The bus already has pull-up resistors on the board.
- The firmware expects I2C address 0x44 (SHT40-AD1B). For an SHT40-BD1B, change `reg` and the node name in `firmware/app.overlay` to 0x45.

I2C2 has no onboard devices, so the M4 can own it. The other exposed bus, on JP2_5/JP2_6 and JP8_3/JP8_5, is I2C1. Linux uses I2C1 for the SGTL5000 audio codec, so do not connect the sensor there.

The baseboard schematic calls this bus `I2C3`. That is the same bus as i.MX7D I2C2.

## Build and deploy

```sh
cd /home/henry/Tests/edm_yocto/sht40-m4
./build.sh --deploy
```

This builds both files and copies them to `/srv/tftp`:

- `zephyr-pico-imx7-m4.bin`, the M4 firmware
- `imx7d-pico-pi-qca-m4.dtb`, the Linux device tree

Reboot the board. The saved U-Boot environment loads both files. The files that were in `/srv/tftp` before the first deploy are kept in `backup/`.

`./build.sh --simulate --deploy` builds firmware that sends made-up readings, marked as simulated. Use it to check the path to Linux without a sensor.

## Display on Linux

The display program is installed on the board in `/srv/nfsroot` and opens full screen at boot. It shows temperature, humidity, dew point and a trend of the last five minutes.

```sh
sht40_display.py               # print readings in the terminal
sht40_display.py --once        # print one reading
sht40_display.py --gui         # open the window on the board display
systemctl stop sht40-display   # close the window
systemctl start sht40-display  # open it again
systemctl disable sht40-display
```

The program must run as root.

To install it on another root filesystem, copy the `linux/` directory to the board and run `sh install.sh` there.

The M4 also prints its readings on UART6 (JP2_3, JP2_4, JP2_8) at 115200 8N1.

## How it works

`DESIGN.md` explains the design in full.

**Firmware** (`firmware/`). Zephyr's `sht4x` driver reads the sensor in high-precision mode at 100 kHz. The overlay moves I2C2 to the UART2 pads, because the stock `pico_pi` I2C2 pin group uses pads that carry SPI on this board. If the sensor is missing or a read fails, the firmware keeps retrying, so a sensor connected later is picked up. `CONFIG_APP_SAMPLE_PERIOD_MS` sets the interval.

**Shared memory.** The last 4 KB of TCMU holds the block described in `firmware/src/sht40_shm.h`. The M4 writes it at 0x20007000 and Linux reads it at 0x00807000. A sequence counter and checksum let Linux reject a half-written block. Zephyr has no RPMsg support for this board, which is why shared memory is used.

**Linux device tree.** `sources/meta-tn-imx-bsp/recipes-kernel/linux/file/0002-arm-dts-pico-imx7-m4-sht40-i2c2.patch` changes `imx7d-pico-pi-qca-m4.dts`:

- It disables I2C2 in Linux, so `/dev/i2c-1` is gone.
- It exports the shared block as `/sys/devices/platform/soc/807000.sram/807000.sram`.
- It keeps the I2C2 and UART6 clocks on. Linux otherwise turns off clocks it does not use, which stops the M4's peripherals. The `mmio-sram` driver holds one clock per node, so a second, unused node at 0x806000 holds the UART6 clock.

The patch is listed in `linux-tn-imx_6.18.bbappend`, so the next Yocto kernel build includes it. Only the device tree changes; the kernel image stays the same.

## Troubleshooting

| Message | Check |
|---|---|
| SHT40 not found at 0x44 on I2C2 | Wiring, SDA/SCL order, 3.3 V supply, sensor address |
| Shared memory not found | The board booted with the old device tree |
| M4 firmware is not running | The board booted with the old M4 firmware |
| No update from the M4 | The M4 stopped updating; look at the UART6 output and reboot |

## Going back

```sh
cp backup/* /srv/tftp/
```

Then run `systemctl disable --now sht40-display` on the board and reboot.

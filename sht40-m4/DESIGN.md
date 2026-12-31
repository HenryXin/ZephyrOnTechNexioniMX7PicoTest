# SHT40 on the PICO-PI-IMX7: design

This document explains how the SHT40 system is built and why. For setup and usage, see `README.md`.

## 1. Overview

The i.MX7D has two kinds of processor. The Cortex-M4 runs Zephyr and owns the sensor. The Cortex-A7 runs Linux and presents the readings. The two sides exchange data through a small block of shared on-chip memory.

```text
                           +----------------------------+
  +-------+  I2C2 100 kHz  | Cortex-M4 (Zephyr)         |
  | SHT40 | <------------> | sht4x driver -> main loop  |
  +-------+  addr 0x44     +------+--------------+------+
                                  |              |
                    UART6 debug   |              | writes once per second
                    output        v              v
                           JP2_3 / JP2_4   +----------------------+
                                           | Shared block in TCMU |
                                           | 60 bytes             |
                                           +----------+-----------+
                                                      | read every 250 ms
                                                      v
                           +-------------------------------------+
                           | Cortex-A7 (Linux)                   |
                           | mmio-sram driver -> sysfs file      |
                           | sht40_display.py -> console or GUI  |
                           +-------------------------------------+
```

Responsibilities are split as follows:

| Component | Responsibility |
|---|---|
| U-Boot | Loads and starts the M4 firmware, then boots Linux |
| M4 firmware | Drives I2C2, reads the sensor, validates and converts data, publishes it |
| Linux kernel | Leaves I2C2 and UART6 to the M4, keeps their clocks on, exposes shared memory |
| Linux application | Reads shared memory, checks it, and displays the result |

## 2. Design goals and constraints

- The M4 alone operates the sensor. Linux never touches its I2C bus.
- The firmware must fit in 32 KB of code memory (TCML).
- The existing boot flow should keep working without changes to the U-Boot environment.
- No kernel rebuild should be needed.
- The Linux side must work on the root filesystem the board runs, whose Python has neither `mmap` nor `ctypes`.
- A missing or failing sensor must be reported and must recover without a reboot.

## 3. Hardware

### Choice of I2C bus

| Bus | Where it is exposed | Onboard devices | Decision |
|---|---|---|---|
| I2C1 | JP2_5/JP2_6, JP8_3/JP8_5 | SGTL5000 audio codec | Left to Linux |
| I2C2 | JP8_27/JP8_28 | None | Given to the M4 |
| I2C4 | Touch and camera connectors | PMIC, touch controller | Left to Linux |

Two cores driving one I2C controller would corrupt each other's transfers. I2C2 is the only exposed bus with no other users, so it can belong entirely to the M4.

### Signal path

```text
i.MX7D I2C2 --> UART2_RX/TX pads (1.8 V) --> TXS0102 level shifter --> JP8 (3.3 V) --> SHT40
```

| SHT40 | JP8 pin | i.MX7D pad | Ball |
|---|---|---|---|
| VCC (3.3 V) | JP8_17 | | |
| GND | JP8_25 | | |
| SDA | JP8_27 | UART2_TX_DATA | L6 |
| SCL | JP8_28 | UART2_RX_DATA | L5 |

The baseboard schematic names this net `I2C3`. The module provides pull-up resistors on the bus.

## 4. Boot sequence

1. U-Boot runs the saved `netboot` command.
2. It loads `zephyr-pico-imx7-m4.bin` over TFTP to 0x81800000 and copies it to TCML at 0x7F8000.
3. `bootaux 0x7F8000` starts the M4. The firmware begins sampling immediately.
4. U-Boot loads the kernel and `imx7d-pico-pi-qca-m4.dtb` and starts Linux.
5. Early in boot, the Linux `mmio-sram` driver claims the shared block and holds the M4's peripheral clocks.
6. systemd starts `sht40-display.service`, which opens the window on the board display.

The M4 does not wait for Linux. When Linux comes up, the latest reading is already in shared memory.

## 5. M4 firmware

Source is in `firmware/`, built for the Zephyr board `pico_pi/mcimx7d/m4`.

### Configuration

`app.overlay` adapts the stock board support:

- **Pin mux.** The stock `i2c2_default` group uses the I2C2_SCL and I2C2_SDA pads, which carry SPI on this board. A new group, `i2c2_jp8`, routes I2C2 to the UART2 pads. The pad settings reproduce the value 0x7F that Linux uses for the same bus, and `input-enable` sets the SION bit that I2C needs.
- **Bus speed.** 100 kHz. Each sample moves seven bytes of command and data, so a faster bus gains nothing useful.
- **Sensor node.** `sensirion,sht4x` at 0x44 with high repeatability and `zephyr,deferred-init`, so the application decides when to start the driver.
- **Memory.** Zephyr's RAM is cut to the first 24 KB of TCMU.

`prj.conf` sets the system clock to 240 MHz, the rate Linux selects for the M4, so that one second in firmware is one real second. Size optimization is on and logging and floating-point printing are off. The image uses about 18 KB of the 32 KB code memory and 5 KB of RAM.

### Main loop

```text
publish STARTING
if I2C2 controller failed: publish BUS_ERROR forever

every CONFIG_APP_SAMPLE_PERIOD_MS (default 1000):
    if sensor not present:
        probe sensor
        on failure: publish NO_SENSOR
    if sensor present:
        read sample
        on failure: publish READ_ERROR and mark sensor absent
        on success: publish OK and print to UART6
    sleep for the rest of the period
```

The sleep time subtracts the time spent measuring, so the period stays steady.

### Probing

1. Send soft reset (0x94) and wait 2 ms.
2. Send read serial number (0x89), wait 2 ms, and read six bytes.
3. Check the CRC-8 of both 16-bit words (polynomial 0x31, initial value 0xFF).
4. Start the Zephyr driver with `device_init()`.

Checking the serial number first confirms that the device answering is an SHT4x. Because the driver starts only after a successful probe, and probing repeats every period, a sensor attached after boot is found automatically.

### Measurement

Zephyr's `sht4x` driver sends the high-precision command 0xFD, waits 8.3 ms, reads six bytes and checks both CRCs. It converts the raw values with the datasheet formulas:

```text
T  [°C]  = -45 + 175 * raw_t  / 65535
RH [%]   =  -6 + 125 * raw_rh / 65535
```

The application stores both as integers in thousandths of a unit and clamps humidity to 0–100 %. Integers keep the shared layout simple and avoid floating point in the firmware. The sensor's heater is not used.

### Error reporting

Each failed attempt increments `errors` and records `last_errno`. A failed read sends the loop back to probing. On UART6 an error is printed when it first appears and then every tenth failure.

### Simulation mode

`CONFIG_APP_SIMULATE=y` replaces the sensor with a 60-sample triangle wave and sets a flag in the shared block. It exercises everything except the I2C transfers and is off by default.

## 6. Communication between the cores

### Why shared memory

| Option | Assessment |
|---|---|
| RPMsg | Zephyr's `pico_pi` support has no RPMsg. The kernel's `imx_rpmsg_tty` is a module, and the running root filesystem has no modules for this kernel. |
| Messaging Unit registers | Needs a Linux driver or raw register access from user space. |
| Shared memory in DDR | The M4's view of DDR can be cached, so coherency would need care. |
| Shared memory in TCMU | Chosen. Uncached, unused by Linux, and needs no new kernel code. |

One-way data at one sample per second does not need interrupts or a message queue. Keeping only the latest sample is enough, and any number of readers can look at it at once.

### Memory map

| Region | M4 address | A7 address | Size | Use |
|---|---|---|---|---|
| TCML | 0x1FFF8000 | 0x007F8000 | 32 KB | Firmware code |
| TCMU | 0x20000000 | 0x00800000 | 24 KB | Zephyr RAM |
| TCMU | 0x20006000 | 0x00806000 | 4 KB | Unused, holds the UART6 clock (section 7) |
| TCMU | 0x20007000 | 0x00807000 | 4 KB | Shared block |

### Layout

Defined in `firmware/src/sht40_shm.h` and mirrored in `linux/sht40_display.py`. Every field is a 32-bit little-endian word.

| Offset | Field | Meaning |
|---|---|---|
| 0x00 | `magic` | 0x30344853, the bytes "SH40" |
| 0x04 | `version` | Layout version, 1 |
| 0x08 | `seq` | Sequence counter, odd while being written |
| 0x0C | `sample` | Number of successful measurements |
| 0x10 | `uptime_ms` | M4 uptime at the last update |
| 0x14 | `status` | 0 starting, 1 OK, 2 no sensor, 3 read error, 4 bus error |
| 0x18 | `temp_mc` | Temperature in m°C, signed |
| 0x1C | `rh_mpct` | Humidity in m%RH |
| 0x20 | `serial` | Sensor serial number |
| 0x24 | `errors` | Total failed attempts |
| 0x28 | `last_errno` | Error of the last attempt, 0 when OK |
| 0x2C | `flags` | Bit 0 marks simulated data |
| 0x30 | `period_ms` | Sampling period |
| 0x34 | `i2c_addr` | Sensor address |
| 0x38 | `checksum` | 32-bit sum of the 14 preceding words |

During an error the temperature and humidity fields keep their last values. Readers must check `status` before using them.

### Consistency

The protocol is a sequence lock with one writer. The M4 never waits for Linux.

Writer (M4):

1. Build the new record in private memory and add 2 to `seq`.
2. Write the odd value `seq - 1`, then a memory barrier.
3. Write the other fields and the checksum, then a barrier.
4. Write the even `seq`.

Reader (Linux):

1. Copy the 60 bytes.
2. Check `magic` and `version`.
3. Accept the copy if `seq` is even, the checksum matches, and a second read of `seq` gives the same value.
4. Otherwise wait 2 ms and retry, up to 20 times.

The checksum is a second guard in case the kernel's copy from shared memory does not read the words in order.

## 7. Linux kernel side

All kernel changes are in one device tree patch, `sources/meta-tn-imx-bsp/recipes-kernel/linux/file/0002-arm-dts-pico-imx7-m4-sht40-i2c2.patch`, applied to `imx7d-pico-pi-qca-m4.dts`.

### Releasing I2C2

`&i2c2 { status = "disabled"; };` stops the Linux I2C driver from binding, so `/dev/i2c-1` disappears and Linux leaves the pins and controller alone.

### Exposing shared memory

A standard `mmio-sram` node at 0x807000 has one child with the `export` property. The kernel then provides the file `/sys/devices/platform/soc/807000.sram/807000.sram`, readable only by root. `no-memory-wc` selects a plain device mapping. Reading an ordinary file avoids `/dev/mem` and `mmap`.

### Keeping clocks on

Late in boot Linux turns off every clock that no driver has claimed. For the M4 that would stop I2C2 and UART6. The stock kernel protects only UART2, which the NXP reference board uses for its M4.

The `mmio-sram` driver enables the first clock listed on its node and holds it for good. The design uses that:

| Node | Clock held |
|---|---|
| `sram@807000` | `IMX7D_I2C2_ROOT_CLK` |
| `sram@806000` | `IMX7D_UART6_ROOT_CLK` |

The driver holds one clock per node, which is the only reason the second node exists. This is a workaround chosen to avoid patching and rebuilding the kernel. The driver probes early, before unused clocks are disabled. Both clocks run from the 24 MHz oscillator, as the firmware configured them.

## 8. Linux application

`linux/sht40_display.py` is a single Python 3 program.

### Reading and health checks

`Reader` decodes the block and converts values to °C and %RH. It watches `seq`. If `seq` has not changed for three sampling periods, and at least 5 seconds, the data is reported as stale. The firmware advances `seq` on every update, including errors, so a frozen counter means the M4 has stopped.

Both front ends poll every 250 ms and react only to new data.

### Console mode

This is the default. Each new sample prints one line:

```text
03:01:07 #297  22.48 C  45.85 %RH  (dew point 10.2 C)
```

A repeated error is printed once. `--once` prints a single result and exits with 0 for a valid reading or 1 otherwise. Console mode uses only the standard library.

### GUI mode

`--gui` opens a full-screen GTK 3 window sized for the 800x480 panel. It shows both values, Fahrenheit, dew point, minimum and maximum, and a trend of the last 300 samples. On an error the values are blanked and the cause is shown.

GTK 3 was chosen because it is present in both the X11-based 6.12 image and the Wayland-based 6.18 image. The program finds a Wayland or X11 socket by itself and waits up to 60 seconds for one.

### Dew point

Computed on the Linux side with the Magnus formula:

```text
g  = ln(RH / 100) + 17.62 * T / (243.12 + T)
Td = 243.12 * g / (17.62 - g)
```

### Autostart

`sht40-display.service` starts the GUI at boot, only if the shared memory file exists, and restarts it on failure. The unit is deliberately not ordered after `xserver-nodm.service`. That ordering delayed the X server's shutdown until after D-Bus had stopped and held up reboot for 90 seconds.

## 9. Build and deployment

`build.sh` builds the firmware with `west` and compiles the device tree directly from the Yocto kernel source, applying the patch to a temporary copy. Output goes to `out/`. With `--deploy` both files are copied to `/srv/tftp` under the names U-Boot already loads, and the original files are saved once in `backup/`.

The same patch is listed in `linux-tn-imx_6.18.bbappend`, so a full Yocto build produces the same device tree.

`linux/install.sh` installs the program and service on the board.

## 10. Failure handling

| Failure | Detection | Behavior |
|---|---|---|
| Sensor missing | Probe fails | `NO_SENSOR`, retried every period |
| Bad CRC or I2C error | Driver returns an error | `READ_ERROR`, then probe again |
| I2C controller init fails | `i2c_is_ready_dt()` | `BUS_ERROR` |
| Old device tree | sysfs file missing | Message on Linux, service skipped |
| Old firmware | Wrong magic | "M4 firmware is not running." |
| Read during an update | `seq` or checksum check | Retry |
| M4 stopped | `seq` frozen | "No update from the M4." |

## 11. Limitations

- **Latest value only.** There is no buffer. A reader that falls behind skips samples.
- **One direction.** Linux cannot send commands to the M4.
- **No I2C timeout.** Zephyr's `i2c_imx` driver waits indefinitely for its interrupt. If the bus hangs mid-transfer, the M4 stalls and Linux reports stale data.
- **Single-shot reads.** `--once` cannot detect stale data, because that needs observation over time.
- **Fixed address.** Only one sensor address is built in.
- **Root required.** The shared memory file is mode 0600.
- **Suspend.** Behavior across Linux suspend has not been tested.
- **Uptime wrap.** `uptime_ms` wraps after about 49 days. The application does not use it.
- **Duplicated layout.** The C and Python definitions must be changed together, with a new `version`.

## 12. Possible extensions

- Hold the M4 clocks in `drivers/clk/imx/clk-imx7d.c` from a device tree property, replacing the two borrowed `mmio-sram` clocks.
- Add a timeout to the I2C driver.
- Add a command area in shared memory for changing the sampling period or using the heater.
- Add a ring buffer if every sample must be kept.
- Move to RPMsg if the link grows into general messaging.

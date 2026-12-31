/* SPDX-License-Identifier: Apache-2.0 */
/*
 * Read an SHT40 on I2C2 from the i.MX7D Cortex-M4 and publish each reading
 * in shared memory for Linux.
 */

#include <errno.h>
#include <stddef.h>
#include <string.h>

#include <zephyr/device.h>
#include <zephyr/devicetree.h>
#include <zephyr/drivers/i2c.h>
#include <zephyr/drivers/sensor.h>
#include <zephyr/kernel.h>
#include <zephyr/sys/barrier.h>
#include <zephyr/sys/byteorder.h>
#include <zephyr/sys/crc.h>
#include <zephyr/sys/printk.h>
#include <zephyr/sys/util.h>

#include <soc.h>

#include "sht40_shm.h"

#define SHT40_NODE DT_NODELABEL(sht40)

#define SHT40_CMD_RESET       0x94
#define SHT40_CMD_READ_SERIAL 0x89

static const struct device *const sht = DEVICE_DT_GET(SHT40_NODE);
static const struct i2c_dt_spec bus = I2C_DT_SPEC_GET(SHT40_NODE);

static volatile struct sht40_shm *const shm =
	(volatile struct sht40_shm *)DT_REG_ADDR(DT_NODELABEL(sht40_shm));

static union {
	struct sht40_shm s;
	uint32_t w[sizeof(struct sht40_shm) / sizeof(uint32_t)];
} local;
#define state local.s

static void publish(void)
{
	const uint32_t *src = local.w;
	volatile uint32_t *dst = (volatile uint32_t *)shm;
	const size_t words = offsetof(struct sht40_shm, checksum) / sizeof(uint32_t);
	uint32_t sum = 0;

	state.uptime_ms = k_uptime_get_32();
	state.seq += 2;

	shm->seq = state.seq - 1;
	barrier_dmem_fence_full();

	for (size_t i = 0; i < words; i++) {
		sum += src[i];
		if (i != offsetof(struct sht40_shm, seq) / sizeof(uint32_t)) {
			dst[i] = src[i];
		}
	}
	shm->checksum = sum;

	barrier_dmem_fence_full();
	shm->seq = state.seq;
	barrier_dmem_fence_full();
}

static void print_reading(void)
{
	int32_t t = state.temp_mc;
	uint32_t ta = t < 0 ? -t : t;

	printk("SHT40%s #%u: %s%u.%02u C, %d.%02d %%RH\n",
	       (state.flags & SHT40_FLAG_SIMULATED) ? " (simulated)" : "", state.sample,
	       t < 0 ? "-" : "", ta / 1000, (ta % 1000) / 10, state.rh_mpct / 1000,
	       (state.rh_mpct % 1000) / 10);
}

static void record_error(uint32_t status, int err)
{
	bool changed = state.status != status || state.last_errno != err;

	state.status = status;
	state.last_errno = err;
	state.errors++;
	publish();

	/* Report a new failure at once, then about every 10 attempts. */
	if (changed || state.errors % 10 == 0) {
		printk("SHT40: %s on I2C2 address 0x%02x (err %d, %u failures)\n",
		       status == SHT40_STATUS_NO_SENSOR ? "sensor not found" : "read failed",
		       bus.addr, err, state.errors);
	}
}

static bool crc_ok(const uint8_t *w)
{
	return crc8(w, 2, 0x31, 0xff, false) == w[2];
}

static int send_cmd(uint8_t cmd)
{
	int rc = i2c_write_dt(&bus, &cmd, 1);

	k_msleep(2);
	return rc;
}

/* Reset the sensor, check its serial number and start the Zephyr driver. */
static int probe_sensor(void)
{
	uint8_t buf[6];
	int rc;

	rc = send_cmd(SHT40_CMD_RESET);
	if (rc) {
		return rc;
	}
	rc = send_cmd(SHT40_CMD_READ_SERIAL);
	if (rc) {
		return rc;
	}
	rc = i2c_read_dt(&bus, buf, sizeof(buf));
	if (rc) {
		return rc;
	}
	if (!crc_ok(&buf[0]) || !crc_ok(&buf[3])) {
		return -EBADMSG;
	}
	state.serial = ((uint32_t)sys_get_be16(&buf[0]) << 16) | sys_get_be16(&buf[3]);

	rc = device_init(sht);
	if (rc && rc != -EALREADY) {
		return rc;
	}

	printk("SHT40: found on I2C2 address 0x%02x, serial 0x%08x\n", bus.addr, state.serial);
	return 0;
}

static int read_sensor(void)
{
	struct sensor_value temp, rh;
	int rc;

	rc = sensor_sample_fetch(sht);
	if (rc) {
		return rc;
	}
	sensor_channel_get(sht, SENSOR_CHAN_AMBIENT_TEMP, &temp);
	sensor_channel_get(sht, SENSOR_CHAN_HUMIDITY, &rh);

	state.temp_mc = sensor_value_to_milli(&temp);
	/* The SHT4x transfer function extends past 0..100 %RH. */
	state.rh_mpct = CLAMP(sensor_value_to_milli(&rh), 0, 100000);
	return 0;
}

static void simulate(void)
{
	int32_t phase = state.sample % 60;
	int32_t tri = phase < 30 ? phase : 60 - phase;

	state.serial = 0x51a0c0de;
	state.temp_mc = 22000 + tri * 100;
	state.rh_mpct = 50000 - tri * 250;
}

int main(void)
{
	bool present = false;

	memset(&state, 0, sizeof(state));
	state.magic = SHT40_SHM_MAGIC;
	state.version = SHT40_SHM_VERSION;
	state.status = SHT40_STATUS_STARTING;
	state.period_ms = CONFIG_APP_SAMPLE_PERIOD_MS;
	state.i2c_addr = bus.addr;
	if (IS_ENABLED(CONFIG_APP_SIMULATE)) {
		state.flags |= SHT40_FLAG_SIMULATED;
	}
	publish();

	/* Use the always-on gate setting that Linux also uses. */
	CCM_ControlGate(CCM, ccmCcgrGateI2c2, ccmClockNeededAll);

	printk("SHT40 M4 firmware, I2C2 on JP8_27 (SDA) / JP8_28 (SCL)\n");

	if (!i2c_is_ready_dt(&bus)) {
		printk("SHT40: I2C2 controller not ready\n");
		while (true) {
			state.status = SHT40_STATUS_BUS_ERROR;
			state.last_errno = -ENODEV;
			publish();
			k_msleep(CONFIG_APP_SAMPLE_PERIOD_MS);
		}
	}

	while (true) {
		int64_t start = k_uptime_get();
		int rc = 0;

		if (IS_ENABLED(CONFIG_APP_SIMULATE)) {
			simulate();
		} else {
			if (!present) {
				rc = probe_sensor();
				if (rc) {
					record_error(SHT40_STATUS_NO_SENSOR, rc);
				} else {
					present = true;
				}
			}
			if (present) {
				rc = read_sensor();
				if (rc) {
					record_error(SHT40_STATUS_READ_ERROR, rc);
					present = false;
				}
			}
		}

		if (!rc) {
			state.status = SHT40_STATUS_OK;
			state.last_errno = 0;
			state.sample++;
			publish();
			print_reading();
		}

		int64_t left = CONFIG_APP_SAMPLE_PERIOD_MS - (k_uptime_get() - start);

		k_msleep(left > 0 ? left : 1);
	}

	return 0;
}

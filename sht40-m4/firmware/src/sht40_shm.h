/* SPDX-License-Identifier: Apache-2.0 */
/*
 * Shared memory block written by the M4 and read by Linux.
 * All fields are 32-bit little endian. Keep in sync with
 * linux/sht40_display.py.
 *
 * The writer makes seq odd, updates the fields, stores the checksum and
 * makes seq even again. A reader accepts a copy when seq is even, unchanged
 * across the copy, and the checksum matches.
 */
#ifndef SHT40_SHM_H
#define SHT40_SHM_H

#include <stdint.h>

#define SHT40_SHM_MAGIC   0x30344853u /* "SH40" */
#define SHT40_SHM_VERSION 1u

enum sht40_status {
	SHT40_STATUS_STARTING = 0,
	SHT40_STATUS_OK = 1,
	SHT40_STATUS_NO_SENSOR = 2,
	SHT40_STATUS_READ_ERROR = 3,
	SHT40_STATUS_BUS_ERROR = 4,
};

#define SHT40_FLAG_SIMULATED (1u << 0)

struct sht40_shm {
	uint32_t magic;
	uint32_t version;
	uint32_t seq;
	uint32_t sample;       /* number of successful measurements */
	uint32_t uptime_ms;    /* M4 uptime at the last update */
	uint32_t status;       /* enum sht40_status */
	int32_t temp_mc;       /* temperature in milli degrees Celsius */
	int32_t rh_mpct;       /* relative humidity in milli percent */
	uint32_t serial;       /* SHT40 serial number */
	uint32_t errors;       /* number of failed attempts */
	int32_t last_errno;    /* errno of the last failure, 0 when OK */
	uint32_t flags;
	uint32_t period_ms;
	uint32_t i2c_addr;
	uint32_t checksum;     /* sum of all preceding words */
};

#endif /* SHT40_SHM_H */

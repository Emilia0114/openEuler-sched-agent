/* SPDX-License-Identifier: GPL-2.0 */
#ifndef __SCHED_LAT_H
#define __SCHED_LAT_H

#ifndef __VMLINUX_H__
#include <linux/types.h>
#endif

#define SCHED_LAT_BUCKETS 32

enum sched_lat_summary_idx {
	SLAT_WAKEUPS = 0,
	SLAT_SWITCHES = 1,
	SLAT_SUM_NS = 2,
	SLAT_MAX_NS = 3,
	SLAT_SUMMARY_MAX = 4,
};

#endif /* __SCHED_LAT_H */

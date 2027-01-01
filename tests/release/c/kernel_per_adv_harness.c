// Runs the Bluetooth core's own start of a broadcast's periodic advertising
// (test_release_kernel_per_adv.py): hci_start_per_adv_sync() and what it calls, cut out of the
// patched source into extracted.h, in front of a controller that keeps the Core spec's rules for
// one advertising set: no new parameters while it is enabled or its periodic advertising is (Command
// Disallowed; the MT6878's refuses them with the set itself disabled too), periodic advertising only
// on a non-connectable and non-scannable one (Invalid HCI Command Parameters).
//
//   harness SET CONNECTABLE DATA [FAIL [again|refresh]]
//     SET          none, program (made over the management interface, as BlueZ does for a
//                  program) or periodic (a broadcast ran in it before)
//     CONNECTABLE  1: the global connectable setting is on
//     DATA         id (the program's data has a Broadcast ID), other (it has none) or -
//     FAIL         the opcode the controller refuses, 0 for none; "again": a second start without
//                  the refusal; "refresh": then the program's set is added again with a name as its
//                  data, as BlueZ does when the discoverable setting changes
//   → a line for each start: the result, then the commands; at the end the set in the kernel and
//     in the controller, and its data
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uint8_t u8, __u8;
typedef int8_t __s8;
typedef uint16_t u16, __u16, __le16;
typedef uint32_t u32, __u32;
typedef struct { u8 b[6]; } __attribute__((packed)) bdaddr_t;
#undef __packed
#define __packed __attribute__((packed))
#define min_t(type, a, b) ((type)(a) < (type)(b) ? (type)(a) : (type)(b))
#define U16_MAX 0xffff
#define MSEC_PER_SEC 1000
#define cpu_to_le16(x) (x)
#define ERR_PTR(e) ((void *)(intptr_t)(e))
#define PTR_ERR(p) ((int)(intptr_t)(p))
#define IS_ERR(p) ((uintptr_t)(p) >= (uintptr_t)-4095)
#define HCI_CMD_TIMEOUT 0
#define HCI_LE_PER_ADV 1
#define DISCOV_LE_PER_ADV_INT_MIN 0xa0
#define DISCOV_LE_PER_ADV_INT_MAX 0xa0
#define HCI_ADV_TX_POWER_NO_PREFERENCE 0x7f
#define ADDR_LE_DEV_RANDOM 1
#define ADDR_LE_DEV_RANDOM_RESOLVED 3
#define BDADDR_ANY (&(bdaddr_t){{ 0 }})
#define MGMT_ADV_FLAG_CONNECTABLE 1
#define MGMT_ADV_FLAG_SEC_1M (1 << 7)
#define MGMT_ADV_FLAG_SEC_2M (1 << 8)
#define MGMT_ADV_FLAG_SEC_CODED (1 << 9)
#define MGMT_ADV_FLAG_SEC_MASK (7 << 7)
#define MGMT_ADV_PARAM_SCAN_RSP (1 << 16)
#define bt_dev_err(hdev, ...) (fprintf(stderr, __VA_ARGS__), fputc('\n', stderr))

struct hci_dev { bool connectable, per_adv; u32 le_adv_min_interval, le_adv_max_interval; u8 le_adv_channel_map;
		 bdaddr_t random_addr; u8 adv_data[256]; u16 adv_data_len; };

#include "types.h"

struct mgmt_pending_cmd { void *param; };
struct mgmt_cp_add_ext_adv_params { u8 instance; };

struct adv_info {
	bool enabled, periodic, adv_data_changed;
	u8 mesh, instance;
	u32 flags;
	u16 timeout, adv_data_len, per_adv_data_len;
	u8 adv_data[HCI_MAX_EXT_AD_LENGTH], per_adv_data[HCI_MAX_PER_AD_LENGTH];
	__s8 tx_power;
	u32 min_interval, max_interval;
	bdaddr_t random_addr;
};

static struct adv_info the_set;
static bool in_kernel, locked;
static struct { bool there, enabled, periodic, random; u16 properties; } controller;
static unsigned int refused;

static void hci_dev_lock(struct hci_dev *hdev) { if (locked) abort(); locked = true; }
static void hci_dev_unlock(struct hci_dev *hdev) { if (!locked) abort(); locked = false; }
static bool hci_dev_test_flag(struct hci_dev *hdev, int flag) { return hdev->per_adv; }

static struct adv_info *hci_find_adv_instance(struct hci_dev *hdev, u8 instance)
{
	if (!locked)
		abort();
	return in_kernel && instance == the_set.instance ? &the_set : NULL;
}

static struct adv_info *hci_add_per_instance(struct hci_dev *hdev, u8 instance, u32 flags, u8 len,
					     u8 *data, u32 min, u32 max)
{
	if (!locked)
		abort();
	the_set = (struct adv_info){ .instance = instance, .flags = flags, .periodic = true,
				     .per_adv_data_len = len, .min_interval = min, .max_interval = max };
	memcpy(the_set.per_adv_data, data, len);
	in_kernel = true;
	return &the_set;
}

static int hci_remove_adv_instance(struct hci_dev *hdev, u8 instance)
{
	if (!locked)
		abort();
	in_kernel = false;
	return 0;
}

static void hci_set_adv_instance_data(struct hci_dev *hdev, u8 instance, u16 len, u8 *data, u16 rsp, u8 *rsp_data)
{
	if (!locked)
		abort();
	memcpy(the_set.adv_data, data, len);
	the_set.adv_data_len = len;
	the_set.adv_data_changed = true;
}

static u32 hci_adv_instance_flags(struct hci_dev *hdev, u8 instance) { return the_set.flags; }
static bool mgmt_get_connectable(struct hci_dev *hdev) { return hdev->connectable; }
static bool is_advertising_allowed(struct hci_dev *hdev, bool connectable) { return true; }
static bool adv_use_rpa(struct hci_dev *hdev, u32 flags) { return false; }
static bool hci_adv_instance_is_scannable(struct hci_dev *hdev, u8 instance) { return false; }
static void hci_copy_identity_address(struct hci_dev *hdev, bdaddr_t *addr, u8 *type) { }
static void hci_cpu_to_le24(u32 v, u8 dst[3]) { dst[0] = v; dst[1] = v >> 8; dst[2] = v >> 16; }
static int bacmp(const bdaddr_t *a, const bdaddr_t *b) { return memcmp(a, b, sizeof(*a)); }
static void get_random_bytes(void *p, size_t n) { memset(p, 0xab, n); }

static int hci_get_random_address(struct hci_dev *hdev, bool privacy, bool rpa, struct adv_info *adv,
				  u8 *type, bdaddr_t *addr)
{
	*type = privacy ? ADDR_LE_DEV_RANDOM : 0;
	memset(addr, privacy ? 0x2a : 0, sizeof(*addr));
	return 0;
}

// The service data (AD type 0x16) of a UUID, as eir.c finds and writes it
static void *eir_get_service_data(u8 *eir, size_t eir_len, u16 uuid, size_t *len)
{
	for (size_t i = 0; i + 1 < eir_len && eir[i]; i += eir[i] + 1)
		if (eir[i + 1] == 0x16 && (eir[i + 2] | eir[i + 3] << 8) == uuid)
			return eir + i + 4;
	return NULL;
}

static u8 eir_append_service_data(u8 *eir, u16 eir_len, u16 uuid, u8 *data, u8 len)
{
	u8 head[] = { len + 3, 0x16, uuid, uuid >> 8 };

	memcpy(eir + eir_len, head, sizeof(head));
	memcpy(eir + eir_len + sizeof(head), data, len);
	return eir_len + sizeof(head) + len;
}

static u8 eir_create_adv_data(struct hci_dev *hdev, u8 instance, u8 *ptr, u8 size)
{
	memcpy(ptr, the_set.adv_data, the_set.adv_data_len);
	return the_set.adv_data_len;
}

static u8 eir_create_per_adv_data(struct hci_dev *hdev, u8 instance, u8 *ptr)
{
	memcpy(ptr, the_set.per_adv_data, the_set.per_adv_data_len);
	return the_set.per_adv_data_len;
}

static int __hci_cmd_sync_status(struct hci_dev *hdev, u16 opcode, u32 len, const void *param, u32 timeout)
{
	const u8 *p = param;

	if (locked)
		abort();	// a command sleeps
	printf(" %04x%s", opcode, opcode == HCI_OP_LE_SET_EXT_ADV_ENABLE || opcode == HCI_OP_LE_SET_PER_ADV_ENABLE ?
	       (p[0] ? "+" : "-") : "");
	if (opcode == refused || !controller.there)
		return -EIO;
	switch (opcode) {
	case HCI_OP_LE_SET_EXT_ADV_ENABLE:
		controller.enabled = the_set.enabled = p[0];
		return 0;
	case HCI_OP_LE_SET_PER_ADV_PARAMS:
		return controller.properties ? -EINVAL : 0;
	case HCI_OP_LE_SET_PER_ADV_ENABLE:
		controller.periodic = hdev->per_adv = p[0];
		return 0;
	}
	return 0;
}

static int hci_set_adv_set_random_addr_sync(struct hci_dev *hdev, u8 instance, bdaddr_t *addr)
{
	printf(" 2035");
	controller.random = true;
	return 0;
}
static int hci_set_ext_scan_rsp_data_sync(struct hci_dev *hdev, u8 instance) { return 0; }

static int hci_set_ext_adv_params_sync(struct hci_dev *hdev, u8 instance,
				       const struct hci_cp_le_set_ext_adv_params *cp,
				       struct hci_rp_le_set_ext_adv_params *rp)
{
	if (locked)
		abort();
	printf(" %04x", HCI_OP_LE_SET_EXT_ADV_PARAMS);
	if (refused == HCI_OP_LE_SET_EXT_ADV_PARAMS)
		return -EIO;
	if (controller.enabled || controller.periodic)
		return -EBUSY;
	controller.there = true;
	controller.random = false;
	controller.properties = cp->evt_properties;
	return 0;
}

static int hci_set_ext_adv_data_sync(struct hci_dev *hdev, u8 instance);
static int hci_update_adv_data_sync(struct hci_dev *hdev, u8 instance)
{
	return hci_set_ext_adv_data_sync(hdev, instance);
}

#include "extracted.h"

int main(int argc, char **argv)
{
	struct hci_dev hdev = { .connectable = atoi(argv[2]) };
	u8 base[] = { 4, 0x16, 0x51, 0x18, 1 }, id[] = { 6, 0x16, 0x52, 0x18, 1, 2, 3 }, name[] = { 3, 0x30, 'P', 'A' };
	int starts = argc > 5 && !strcmp(argv[5], "again") ? 2 : 1;

	if (strcmp(argv[1], "none")) {
		bool periodic = !strcmp(argv[1], "periodic");

		in_kernel = true;
		the_set = (struct adv_info){ .instance = 1, .enabled = true, .flags = MGMT_ADV_FLAG_SEC_2M,
					     .periodic = periodic };
		if (!strcmp(argv[3], "id"))
			memcpy(the_set.adv_data, id, the_set.adv_data_len = sizeof(id));
		else
			memcpy(the_set.adv_data, name, the_set.adv_data_len = sizeof(name));
		controller.there = controller.enabled = true;
		controller.properties = hdev.connectable && !periodic ? LE_EXT_ADV_CONN_IND : LE_EXT_ADV_NON_CONN_IND;
	}
	refused = argc > 4 ? strtoul(argv[4], NULL, 16) : 0;
	for (int i = 0; i < starts; i++, refused = 0) {
		int err;

		printf("start");
		err = hci_start_per_adv_sync(&hdev, 1, sizeof(base), base, MGMT_ADV_FLAG_SEC_2M, 8, 8, 24);
		printf(" = %d\n", err);
		if (locked)
			abort();
	}
	if (argc > 5 && !strcmp(argv[5], "refresh")) {
		struct mgmt_cp_add_ext_adv_params cp = { .instance = 1 };
		struct mgmt_pending_cmd cmd = { .param = &cp };
		int err;

		printf("refresh");
		the_set.adv_data_len = 0;	// hci_add_adv_instance() of an existing one
		err = add_ext_adv_params_sync(&hdev, &cmd);
		if (!err) {
			hci_dev_lock(&hdev);
			hci_set_adv_instance_data(&hdev, 1, sizeof(name), name, 0, NULL);
			hci_dev_unlock(&hdev);
			err = hci_set_ext_adv_data_sync(&hdev, 1);
		}
		if (!err)
			err = hci_enable_ext_advertising_sync(&hdev, 1);
		printf(" = %d\n", err);
		if (locked)
			abort();
	}
	printf("kernel %s%s\n", in_kernel ? "set" : "none", in_kernel && the_set.periodic ? " periodic" : "");
	printf("controller %04x%s%s%s\n", controller.properties, controller.enabled ? " enabled" : "",
	       controller.periodic ? " periodic" : "", controller.random ? " random" : "");
	printf("data ");
	for (int i = 0; in_kernel && i < the_set.adv_data_len; i++)
		printf("%02x", the_set.adv_data[i]);
	printf("\n");
	return 0;
}

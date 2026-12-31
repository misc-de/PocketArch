// Runs rfkill's own registration and its switching of a whole type (test_release_ctwo_kernel_patches.py):
// rfkill_register(), rfkill_unregister() and __rfkill_switch_all(), cut out of the patched source
// into extracted.h, around drivers that note what they are told.
//
//   harness NAME...   registers one Bluetooth switch per NAME, blocks the type, frees it again and
//                     removes the switches
//   → a line per switch: name, result of the registration, whether userspace learned of it, and
//     what its driver was told (- blocked, + free); then the number of switches left
#include <errno.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define __must_check
#define BUG_ON(c) do { if (c) abort(); } while (0)
#define POLL_INTERVAL 0
#define RFKILL_BLOCK_SW 2
enum rfkill_type { RFKILL_TYPE_ALL, RFKILL_TYPE_WLAN, RFKILL_TYPE_BLUETOOTH, NUM_RFKILL_TYPES };
enum rfkill_operation { RFKILL_OP_ADD, RFKILL_OP_DEL };

struct list_head { struct list_head *next, *prev; };
struct work_struct { bool ready; };
struct delayed_work { struct work_struct work; };
struct device { bool added; };
struct rfkill;
struct rfkill_ops { void (*poll)(struct rfkill *r, void *data); };
struct rfkill {
	struct list_head node;
	struct device dev;
	const struct rfkill_ops *ops;
	struct delayed_work poll_work;
	struct work_struct uevent_work, sync_work;
	enum rfkill_type type;
	unsigned long state;
	unsigned int idx;
	bool registered, persistent;
	int adds, dels;
	char told[16];
	char name[32];
};

static struct list_head rfkill_list = { &rfkill_list, &rfkill_list };
static struct { bool cur, sav; } rfkill_global_states[NUM_RFKILL_TYPES];
static bool rfkill_epo_lock_active;
static int rfkill_global_mutex, system_power_efficient_wq;

static void list_add_tail(struct list_head *n, struct list_head *h)
{
	n->prev = h->prev; n->next = h; h->prev->next = n; h->prev = n;
}
static void list_del_init(struct list_head *n)
{
	n->prev->next = n->next; n->next->prev = n->prev; n->next = n->prev = n;
}
#define list_for_each_entry(p, h, m) for (p = (struct rfkill *)(h)->next; &p->m != (h); p = (struct rfkill *)p->m.next)

static void mutex_lock(int *m) { BUG_ON(*m); *m = 1; }
static void mutex_unlock(int *m) { BUG_ON(!*m); *m = 0; }
#define dev_set_name(dev, ...) ((void)(dev))
static int device_add(struct device *d) { d->added = true; return 0; }
/* The kernel's crash on a device that was never added, and on work that was never set up */
static void device_del(struct device *d) { BUG_ON(!d->added); d->added = false; }
#define INIT_WORK(w, f) ((w)->ready = true)
#define INIT_DELAYED_WORK(w, f) ((w)->work.ready = true)
static void cancel_work_sync(struct work_struct *w) { BUG_ON(!w->ready); }
static void cancel_delayed_work_sync(struct delayed_work *w) { BUG_ON(!w->work.ready); }
#define queue_delayed_work(q, w, t) ((void)(q))
#define schedule_work(w) ((void)(w))
static int rfkill_led_trigger_register(struct rfkill *r) { (void)r; return 0; }
static void rfkill_led_trigger_unregister(struct rfkill *r) { (void)r; }
static void rfkill_global_led_trigger_event(void) { }
static void rfkill_send_events(struct rfkill *r, enum rfkill_operation op) { op == RFKILL_OP_ADD ? r->adds++ : r->dels++; }
static void rfkill_set_block(struct rfkill *r, bool blocked) { strcat(r->told, blocked ? "-" : "+"); }

#include "extracted.h"

int main(int argc, char **argv)
{
	static const struct rfkill_ops ops;
	struct rfkill *r = calloc(argc, sizeof(*r));
	struct list_head *l;
	int i, left = 0;

	for (i = 1; i < argc; i++) {
		r[i].node.next = r[i].node.prev = &r[i].node;
		r[i].ops = &ops;
		r[i].type = RFKILL_TYPE_BLUETOOTH;
		r[i].persistent = true;
		snprintf(r[i].name, sizeof(r[i].name), "%s", argv[i]);
		printf("%s %d", argv[i], rfkill_register(&r[i]));
		printf(" %s\n", r[i].adds ? "seen" : "unseen");
	}
	mutex_lock(&rfkill_global_mutex);
	__rfkill_switch_all(RFKILL_TYPE_BLUETOOTH, true);
	__rfkill_switch_all(RFKILL_TYPE_BLUETOOTH, false);
	mutex_unlock(&rfkill_global_mutex);
	for (i = 1; i < argc; i++) {
		rfkill_unregister(&r[i]);
		BUG_ON(r[i].adds != r[i].dels);
		printf("%s told %s\n", r[i].name, r[i].told);
	}
	for (l = rfkill_list.next; l != &rfkill_list; l = l->next)
		left++;
	printf("left %d\n", left);
	free(r);
	return 0;
}

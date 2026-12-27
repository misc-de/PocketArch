// Runs who may choose a profile (test_release_kernel_apparmor_complain.py): aa_change_profile() with
// its rule check and what makes complain mode let an access through (aa_audit_file(), aa_audit(),
// complain_error()), cut out of the patched source into extracted.h, with the kernel around them
// replaced by the few lines they need.
//
//   harness WHO MODE HOW TARGET
//     WHO     the task's uid, "+" behind it: with CAP_MAC_ADMIN
//     MODE    its label: unconfined, enforce, complain, learning (what complain mode makes up for a
//             program without a rule), ssh or ssh-complain (rules for unconfined and
//             plinius.waydroid), global (enforce, with AppArmor's own complain switch), or two
//             profiles stacked: complain+enforce, ssh-complain+complain
//     HOW     current, exec, stack, stack-exec, test
//     TARGET  the profile asked for
//   → the result (0 or -errno), the label then, the label of the next exec ("-": none), and the
//     type of the message in the log with its info ("-": none)
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>

typedef uint32_t u32;
typedef uint64_t u64;
typedef struct { uid_t val; } kuid_t;
#define __kuid_val(u) ((u).val)
#define GLOBAL_ROOT_UID ((kuid_t){ 0 })
#define GFP_KERNEL 0
#define CAP_MAC_ADMIN 33
#define SIGKILL 9
#define SEND_SIG_NOINFO NULL
#define AA_CHANGE_NOFLAGS 0
#define AA_CHANGE_TEST 1
#define AA_CHANGE_CHILD 2
#define AA_CHANGE_ONEXEC 4
#define AA_CHANGE_STACK 8
#define AA_MAY_ONEXEC 0x20000000
#define AA_MAY_CHANGE_PROFILE 0x40000000
#define OP_CHANGE_PROFILE "change_profile"
#define OP_CHANGE_ONEXEC "change_onexec"
#define OP_STACK "stack"
#define OP_STACK_ONEXEC "stack_onexec"
#define likely(x) (x)
#define unlikely(x) (x)
#define AA_BUG(c) do { if (c) abort(); } while (0)
#define AA_DEBUG(...) ((void)0)
#define ERR_PTR(e) ((void *)(intptr_t)(e))
#define PTR_ERR(p) ((long)(intptr_t)(p))
#define IS_ERR(p) ((uintptr_t)(p) >= (uintptr_t)-4095)
#define IS_ERR_OR_NULL(p) (!(p) || IS_ERR(p))

enum audit_mode { AUDIT_NORMAL, AUDIT_QUIET_DENIED, AUDIT_QUIET, AUDIT_NOQUIET, AUDIT_ALL };
enum audit_type { AUDIT_APPARMOR_AUDIT, AUDIT_APPARMOR_ALLOWED, AUDIT_APPARMOR_DENIED,
		  AUDIT_APPARMOR_KILL, AUDIT_APPARMOR_AUTO };
enum profile_mode { APPARMOR_ENFORCE, APPARMOR_COMPLAIN, APPARMOR_KILL, APPARMOR_UNCONFINED };
static enum profile_mode aa_g_profile_mode;
#define AUDIT_MODE(profile) AUDIT_NORMAL
#define PROFILE_MODE(p, m) (aa_g_profile_mode == (m) || (p)->mode == (m))
#define COMPLAIN_MODE(p) PROFILE_MODE(p, APPARMOR_COMPLAIN)
#define KILL_MODE(p) PROFILE_MODE(p, APPARMOR_KILL)
#define profile_unconfined(p) ((p)->mode == APPARMOR_UNCONFINED)

struct user_namespace { int level; };
struct task_struct { int pid; };
struct aa_perms { u32 allow, audit, quiet, kill; };
struct aa_profile;
struct aa_label { struct aa_profile *vec[3]; char name[128]; };
struct aa_profile {
	struct aa_label label;
	const char *name;
	enum profile_mode mode;
	const char *const *rules;	/* profiles it may change to */
	struct { unsigned int start; } file;
};
struct aa_task_ctx { struct aa_label *nnp, *onexec; };
struct audit_buffer;
struct apparmor_audit_data {
	int error, type;
	const char *op, *name, *info;
	struct aa_label *label, *peer;
	u32 request, denied;
	struct { const char *target; kuid_t ouid; } fs;
};
struct common_audit_data { int type; union { struct task_struct *tsk; } u; struct apparmor_audit_data *apparmor_audit_data; };
#define LSM_AUDIT_DATA_TASK 1
#define aad(sa) ((sa)->apparmor_audit_data)
#define DEFINE_AUDIT_DATA(NAME, T, X) \
	struct apparmor_audit_data NAME##_aad = { .op = (X) }; \
	struct common_audit_data NAME = { .type = (T), .apparmor_audit_data = &NAME##_aad }

static struct user_namespace init_user_ns;
static struct task_struct the_task, *current = &the_task;
static struct aa_task_ctx the_ctx;
static struct aa_label *the_label;
static uid_t the_uid;
static bool mac_admin;
static char logged[256] = "-";

static uid_t from_kuid(struct user_namespace *ns, kuid_t uid) { return uid.val; }
static kuid_t current_uid(void) { return (kuid_t){ the_uid }; }
static bool capable(int cap) { return cap == CAP_MAC_ADMIN && mac_admin; }
static struct aa_task_ctx *task_ctx(struct task_struct *task) { return &the_ctx; }
static bool task_no_new_privs(struct task_struct *task) { return false; }
static int send_sig_info(int sig, void *info, struct task_struct *task) { abort(); }
static struct aa_label *aa_get_current_label(void) { return the_label; }
static struct aa_label *aa_get_label(struct aa_label *label) { return label; }
static void aa_put_label(struct aa_label *label) { }
static struct aa_profile *labels_profile(struct aa_label *label) { return label->vec[0]; }
static bool aa_label_is_unconfined_subset(struct aa_label *set, struct aa_label *sub) { abort(); }
static void file_audit_cb(struct audit_buffer *ab, void *va) { }

/* All of them, as the kernel's flag of a label */
static bool unconfined(struct aa_label *label)
{
	for (struct aa_profile **p = label->vec; *p; p++)
		if (!profile_unconfined(*p))
			return false;
	return true;
}

/* As the kernel's: every profile is asked, the last error counts */
#define fn_for_each_in_ns(L, P, FN) ({ \
	int __E = 0; \
	for (struct aa_profile **__p = (L)->vec; ((P) = *__p); __p++) { \
		int __e = (FN); \
		if (__e) \
			__E = __e; \
	} \
	__E; })
/* Every profile of the label changes to the same target here */
#define fn_label_build_in_ns(L, P, GFP, FN, OTHER) ((P) = (L)->vec[0], (FN))

static void name_label(struct aa_label *label)
{
	*label->name = 0;
	for (struct aa_profile **p = label->vec; *p; p++)
		sprintf(label->name + strlen(label->name), "%s%s", p == label->vec ? "" : "//&", (*p)->name);
}

static struct aa_label *aa_label_merge(struct aa_label *a, struct aa_label *b, int gfp)
{
	static struct aa_label merged;

	merged.vec[0] = b->vec[0];
	merged.vec[1] = a->vec[0];
	name_label(&merged);
	return &merged;
}

static const char *const no_rules[] = { NULL };
static const char *const ssh_rules[] = { "unconfined", "plinius.waydroid", NULL };
static struct aa_profile loaded[] = {
	{ .name = "unconfined", .mode = APPARMOR_UNCONFINED, .rules = no_rules },
	{ .name = "plinius.chatty", .mode = APPARMOR_ENFORCE, .rules = no_rules },
	{ .name = "plinius.waydroid", .mode = APPARMOR_ENFORCE, .rules = no_rules },
};

static struct aa_label *aa_label_parse(struct aa_label *base, const char *str, int gfp, bool create, bool force)
{
	for (size_t i = 0; i < sizeof(loaded) / sizeof(loaded[0]); i++)
		if (!strcmp(loaded[i].name, str))
			return &loaded[i].label;
	return ERR_PTR(-ENOENT);
}

static struct aa_profile *aa_new_null_profile(struct aa_profile *parent, bool hat, const char *base, int gfp)
{
	static struct aa_profile null;
	static char name[128];

	snprintf(name, sizeof(name), "%s//null-%s", parent->name, base);
	null = (struct aa_profile){ .name = name, .mode = APPARMOR_COMPLAIN, .rules = no_rules };
	null.label.vec[0] = &null;
	name_label(&null.label);
	return &null;
}

static int change_profile_perms(struct aa_profile *profile, struct aa_label *target, bool stack,
				u32 request, unsigned int start, struct aa_perms *perms)
{
	*perms = (struct aa_perms){ 0 };
	if (profile_unconfined(profile)) {
		perms->allow = request;
		return 0;
	}
	for (const char *const *rule = profile->rules; *rule; rule++)
		if (!strcmp(*rule, target->name)) {
			perms->allow = request;
			return 0;
		}
	return -EACCES;
}

static int may_change_ptraced_domain(struct aa_label *to, const char **info) { return 0; }

static int aa_replace_current_label(struct aa_label *label)
{
	the_label = label;
	return 0;
}

static void aa_set_current_onexec(struct aa_label *label, bool stack) { the_ctx.onexec = label; }

static void aa_audit_msg(int type, struct common_audit_data *sa, void (*cb)(struct audit_buffer *, void *))
{
	static const char *const names[] = { "AUDIT", "ALLOWED", "DENIED", "KILLED" };

	aad(sa)->type = type;
	snprintf(logged, sizeof(logged), "%s %s", names[type], aad(sa)->info ? aad(sa)->info : "");
}

#include "extracted.h"

int main(int argc, char **argv)
{
	static struct aa_profile profiles[] = {
		{ .name = "plinius.obexd", .rules = no_rules },
		{ .name = "plinius.ssh", .rules = ssh_rules },
		{ .name = "plinius.obexd//null-/usr/bin/env", .mode = APPARMOR_COMPLAIN, .rules = no_rules },
		{ .name = "other", .mode = APPARMOR_ENFORCE, .rules = no_rules },
	};
	static struct aa_label stacked;
	const char *how;
	int flags = 0, error;

	if (argc != 5)
		return 2;
	for (size_t i = 0; i < sizeof(loaded) / sizeof(loaded[0]); i++) {
		loaded[i].label.vec[0] = &loaded[i];
		name_label(&loaded[i].label);
	}
	for (size_t i = 0; i < sizeof(profiles) / sizeof(profiles[0]); i++) {
		profiles[i].label.vec[0] = &profiles[i];
		name_label(&profiles[i].label);
	}
	the_uid = strtoul(argv[1], NULL, 10);
	mac_admin = argv[1][strlen(argv[1]) - 1] == '+';

	if (strstr(argv[2], "complain")) {
		profiles[0].mode = APPARMOR_COMPLAIN;
		profiles[1].mode = APPARMOR_COMPLAIN;
	}
	if (!strcmp(argv[2], "unconfined"))
		the_label = &loaded[0].label;
	else if (!strcmp(argv[2], "learning"))
		the_label = &profiles[2].label;
	else if (!strcmp(argv[2], "ssh") || !strcmp(argv[2], "ssh-complain"))
		the_label = &profiles[1].label;
	else if (strchr(argv[2], '+')) {
		stacked.vec[0] = &profiles[strncmp(argv[2], "ssh", 3) ? 0 : 1];
		stacked.vec[1] = &profiles[strstr(argv[2], "+enforce") ? 3 : 0];
		name_label(&stacked);
		the_label = &stacked;
	} else
		the_label = &profiles[0].label;
	if (!strcmp(argv[2], "global"))
		aa_g_profile_mode = APPARMOR_COMPLAIN;

	how = argv[3];
	if (!strcmp(how, "test"))
		flags = AA_CHANGE_TEST;
	if (strstr(how, "exec"))
		flags |= AA_CHANGE_ONEXEC;
	if (strstr(how, "stack"))
		flags |= AA_CHANGE_STACK;
	error = aa_change_profile(argv[4], flags);
	printf("%d %s %s %s\n", error, the_label->name, the_ctx.onexec ? the_ctx.onexec->name : "-", logged);
	return 0;
}

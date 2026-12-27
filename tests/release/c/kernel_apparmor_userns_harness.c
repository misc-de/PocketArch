// Runs how AppArmor chooses the label of a program at exec (test_release_kernel_apparmor_userns.py):
// profile_transition(), x_to_label(), x_table_lookup(), find_attach() and the function between them,
// and who may choose a profile (aa_regular_user()), cut out of the patched source into extracted.h,
// with the kernel around them replaced by the few lines they need.
//
//   harness exec NAMESPACE RULE PATH [hidden]
//     NAMESPACE  init or own: the task's user namespace
//     RULE       unconfined, or how the task's profile lets it start PATH: none, px, pux, pix, cx,
//                cix (a profile of its own for the program), named (px -> /usr/bin/chatty)
//     hidden     PATH lies in another mount namespace (/proc/PID/root/…)
//   → the new label or "error N", and whether the environment is scrubbed
//   harness uid UID... → for each id 1 (a person's) or 0
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>

typedef uint32_t u32;
typedef struct { uid_t val; } kuid_t;
#define __kuid_val(u) ((u).val)
#define GFP_KERNEL 0
#define MAY_EXEC 1
#define AA_X_INDEX_MASK 0x03ff
#define AA_X_TYPE_MASK 0x0c00
#define AA_X_NONE 0x0000
#define AA_X_NAME 0x0400
#define AA_X_TABLE 0x0800
#define AA_X_UNSAFE 0x1000
#define AA_X_CHILD 0x2000
#define AA_X_INHERIT 0x4000
#define AA_X_UNCONFINED 0x8000
#define FLAG_NULL 1
#define FLAG_IX_ON_NAME_ERROR 2
#define DFA_START 1
#define DEBUG_ON 0
#define OP_EXEC "exec"
#define fallthrough __attribute__((__fallthrough__))
#define max(a, b) ((a) > (b) ? (a) : (b))
#define READ_ONCE(x) (x)
#define AA_BUG(c) do { if (c) abort(); } while (0)
#define AA_DEBUG(...) ((void)0)
#define dbg_printk(...) ((void)0)
#define aa_label_printk(...) ((void)0)
#define rcu_read_lock() ((void)0)
#define rcu_read_unlock() ((void)0)
#define COMPLAIN_MODE(profile) false
#define ERR_PTR(e) ((void *)(intptr_t)(e))
#define PTR_ERR(p) ((long)(intptr_t)(p))
#define IS_ERR(p) ((uintptr_t)(p) >= (uintptr_t)-4095)

struct user_namespace { int level; };
struct path { const char *name; bool hidden; };
struct file { struct path f_path; };
struct linux_binprm { struct file *file; const char *filename; };
struct path_cond { kuid_t uid; mode_t mode; };
struct aa_perms { u32 allow, xindex; };
struct aa_label { int flags; void *proxy; };
/* The kernel's lists are linked through base.list: one pointer does here */
struct list_head { struct aa_profile *first; };
struct aa_ns;
struct aa_profile {
	struct aa_label label;
	struct { const char *name; struct aa_profile *next; struct list_head profiles; } base;
	struct aa_ns *ns;
	void *xmatch;
	int xmatch_len, xattr_count, path_flags;
	const char *disconnected;
	struct { void *dfa; unsigned int start; struct { char **table; } trans; } file;
};
struct aa_ns { struct { struct list_head profiles; } base; struct aa_profile *unconfined; long revision; };
#define list_for_each_entry_rcu(pos, head, member) \
	for (pos = (head)->first; pos; pos = pos->base.next)

static struct user_namespace init_user_ns, own_user_ns = { 1 };
static struct user_namespace *the_user_ns = &init_user_ns;
static struct aa_ns root_ns;
static struct aa_profile the_unconfined, app, chatty, child;
static u32 rule;

#define current_user_ns() the_user_ns
#define ns_unconfined(ns) (&(ns)->unconfined->label)
#define profile_unconfined(profile) ((profile) == &the_unconfined)

static uid_t from_kuid(struct user_namespace *ns, kuid_t uid) { return uid.val; }
static struct aa_label *aa_get_newest_label(struct aa_label *label) { return label; }
static struct aa_profile *aa_get_newest_profile(struct aa_profile *profile) { return profile; }
static bool aa_get_profile_not0(struct aa_profile *profile) { return true; }
static void aa_put_profile(struct aa_profile *profile) { }
static void aa_put_label(struct aa_label *label) { }
/* No profile here has a pattern: these stay unused */
static unsigned int aa_dfa_leftmatch(void *dfa, unsigned int start, const char *str, unsigned int *count) { abort(); }
static u32 dfa_user_allow(void *dfa, unsigned int state) { abort(); }
static int aa_xattrs_match(const struct linux_binprm *bprm, struct aa_profile *profile, unsigned int state) { abort(); }
static struct aa_profile *aa_new_null_profile(struct aa_profile *parent, bool hat, const char *base, int gfp) { abort(); }

static struct aa_profile *find(struct list_head *head, const char *name)
{
	struct aa_profile *p;

	for (p = head->first; p && strcmp(p->base.name, name); p = p->base.next)
		;
	return p;
}

static struct aa_profile *aa_find_child(struct aa_profile *parent, const char *name)
{
	return find(&parent->base.profiles, name);
}

static struct aa_label *aa_label_parse(struct aa_label *base, const char *str, int gfp, bool create, bool force)
{
	struct aa_profile *p = find(&root_ns.base.profiles, str);

	return p ? &p->label : ERR_PTR(-ENOENT);
}

/* As aa_path_name() for a file of another mount namespace: no name, unless the profile has
 * attach_disconnected, and then with what attach_disconnected.path= puts before it */
static int aa_path_name(const struct path *path, int flags, char *buffer, const char **name,
			const char **info, const char *disconnected)
{
	*name = path->name + (path->hidden && !flags);
	if (!path->hidden)
		return 0;
	if (!flags)
		return -EACCES;
	sprintf(buffer, "%s%s", disconnected ? disconnected : "", path->name);
	*name = buffer;
	return 0;
}

static unsigned int aa_str_perms(void *dfa, unsigned int start, const char *name,
				 struct path_cond *cond, struct aa_perms *perms)
{
	perms->allow = rule ? MAY_EXEC : 0;
	perms->xindex = rule;
	return 0;
}

static int aa_audit_file(struct aa_profile *profile, struct aa_perms *perms, const char *op, u32 request,
			 const char *name, const char *target, struct aa_label *tlabel, kuid_t ouid,
			 const char *info, int error)
{
	return error;
}

#include "extracted.h"

static const struct { const char *name; u32 xindex; } rules[] = {
	{ "none", 0 },
	{ "px", AA_X_NAME },
	{ "pux", AA_X_NAME | AA_X_UNCONFINED | AA_X_UNSAFE },
	{ "pix", AA_X_NAME | AA_X_INHERIT },
	{ "cx", AA_X_NAME | AA_X_CHILD },
	{ "cix", AA_X_NAME | AA_X_CHILD | AA_X_INHERIT },
	{ "named", AA_X_TABLE },
};

int main(int argc, char **argv)
{
	static char *table[] = { "/usr/bin/chatty" };
	char buffer[4096];
	struct file file = { { NULL, false } };
	struct linux_binprm bprm = { &file, NULL };
	struct path_cond cond = { { 0 }, 0755 };
	struct aa_profile *from = &app;
	struct aa_label *new;
	bool scrub = false;

	if (argc > 2 && !strcmp(argv[1], "uid")) {
		for (char **a = argv + 2; *a; a++)
			printf("%d\n", aa_regular_user((kuid_t){ strtoul(*a, NULL, 10) }));
		return 0;
	}
	if (argc < 5)
		return 2;
	the_unconfined.base.name = "unconfined";
	app.base.name = "app";
	chatty.base.name = "/usr/bin/chatty";
	child.base.name = "/usr/bin/helper";
	/* What tells one label from another */
	the_unconfined.label.proxy = &the_unconfined;
	app.label.proxy = &app;
	chatty.label.proxy = &chatty;
	child.label.proxy = &child;
	the_unconfined.label.flags = FLAG_IX_ON_NAME_ERROR;
	app.path_flags = 1;
	app.disconnected = "/disconnected";
	app.file.trans.table = table;
	the_unconfined.ns = app.ns = chatty.ns = child.ns = &root_ns;
	root_ns.unconfined = &the_unconfined;
	root_ns.base.profiles.first = &app;
	app.base.next = &chatty;
	app.base.profiles.first = &child;

	the_user_ns = !strcmp(argv[2], "init") ? &init_user_ns : &own_user_ns;
	if (!strcmp(argv[3], "unconfined"))
		from = &the_unconfined;
	for (size_t i = 0; i < sizeof(rules) / sizeof(rules[0]); i++)
		if (!strcmp(argv[3], rules[i].name))
			rule = rules[i].xindex;
	bprm.filename = file.f_path.name = argv[4];
	file.f_path.hidden = argc > 5;

	new = profile_transition(from, &bprm, buffer, &cond, &scrub);
	if (IS_ERR(new))
		printf("error %ld", -PTR_ERR(new));
	else
		printf("%s", ((struct aa_profile *)new)->base.name);
	puts(scrub ? " scrubbed" : "");
	return 0;
}

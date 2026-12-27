// Runs AppArmor's own check of a file's use (test_release_kernel_apparmor_memfd.py): aa_file_perm(),
// __file_no_path_perm() and __aa_path_perm(), cut out of the patched source into extracted.h, with
// the kernel around them replaced by the few lines they need.
//
//   harness MODE KIND LABEL_OF_FILE REQUEST ALLOWED...
//     MODE      enforce, complain or unconfined: the program's profile
//     KIND      path (a file with one), nopath (memfd), socket or device (no path, no regular file)
//     LABEL_OF_FILE  own (opened by the program) or unconfined (handed over by an unconfined one)
//     REQUEST   letters of "rwm"
//     ALLOWED   names the profile lets be mapped as code
//   → the result, then the name it was asked for, "-" if none
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>

typedef uint32_t u32;
typedef struct { uid_t val; } kuid_t;
#define MAY_WRITE 2
#define MAY_READ 4
#define AA_EXEC_MMAP 0x10000
#define PATH_SOCK_COND 0x100
#define AA_BUG(c) ((void)(c))
#define rcu_read_lock() ((void)0)
#define rcu_read_unlock() ((void)0)
#define rcu_dereference(p) (p)
#define PROFILE_MEDIATES_AF(profile, af) true

struct path_cond { kuid_t uid; mode_t mode; };
struct aa_perms { u32 allow; };
struct aa_label { bool unconfined, complain; };
struct aa_profile { struct aa_label label; struct { void *dfa; unsigned int start; } file; };
struct aa_file_ctx { struct aa_label *label; u32 allow; };
struct inode { mode_t i_mode; };
struct dentry { bool mediated; };
struct file { struct { struct dentry *dentry; void *mnt; } f_path; struct inode inode; struct aa_file_ctx ctx; };

static struct aa_profile the_profile;
static char **allowed;
static const char *asked = "-";

static struct aa_file_ctx *file_ctx(struct file *file) { return &file->ctx; }
static struct inode *file_inode(struct file *file) { return &file->inode; }
static void *file_mnt_user_ns(struct file *file) { return NULL; }
static kuid_t i_uid_into_mnt(void *ns, struct inode *inode) { return (kuid_t){ 32011 }; }
static bool path_mediated_fs(struct dentry *dentry) { return dentry->mediated; }
static bool unconfined(struct aa_label *label) { return label->unconfined; }
static bool profile_unconfined(struct aa_profile *profile) { return profile->label.unconfined; }
static bool aa_label_is_subset(struct aa_label *set, struct aa_label *sub) { return set == sub; }
static struct aa_label *aa_get_newest_label(struct aa_label *label) { return label; }
static void aa_put_label(struct aa_label *label) { }
#define fn_for_each_confined(label, profile, fn) \
	(profile = &the_profile, unconfined(label) ? 0 : (fn))

static unsigned int aa_str_perms(void *dfa, unsigned int start, const char *name,
				 struct path_cond *cond, struct aa_perms *perms)
{
	asked = name;
	perms->allow = MAY_READ | MAY_WRITE;
	for (char **a = allowed; *a; a++)
		if (!strcmp(*a, name))
			perms->allow |= AA_EXEC_MMAP;
	return 0;
}

/* As aa_audit() ends: complain mode logs and lets it pass */
static int aa_audit_file(struct aa_profile *profile, struct aa_perms *perms, const char *op, u32 request,
			 const char *name, const char *target, struct aa_label *tlabel, kuid_t ouid,
			 const char *info, int error)
{
	return profile->label.complain ? 0 : error;
}

static int __file_path_perm(const char *op, struct aa_label *label, struct aa_label *flabel, struct file *file,
			    u32 request, u32 denied, bool in_atomic)
{
	asked = "its path";
	return 0;
}

static int __file_sock_perm(const char *op, struct aa_label *label, struct aa_label *flabel,
			    struct file *file, u32 request, u32 denied)
{
	asked = "its socket";
	return 0;
}

#include "extracted.h"

int main(int argc, char **argv)
{
	static struct aa_label handed_over = { .unconfined = true };
	struct dentry dentry = { 0 };
	struct file file = { { &dentry, &dentry }, { S_IFREG | 0777 }, { NULL, 0 } };
	u32 request = 0;

	if (argc < 5)
		return 2;
	the_profile.label.unconfined = !strcmp(argv[1], "unconfined");
	the_profile.label.complain = !strcmp(argv[1], "complain");
	dentry.mediated = !strcmp(argv[2], "path");
	if (!strcmp(argv[2], "socket"))
		file.inode.i_mode = S_IFSOCK;
	else if (!strcmp(argv[2], "device"))
		file.inode.i_mode = S_IFCHR;
	file.ctx.label = !strcmp(argv[3], "own") ? &the_profile.label : &handed_over;
	request |= strchr(argv[4], 'r') ? MAY_READ : 0;
	request |= strchr(argv[4], 'w') ? MAY_WRITE : 0;
	request |= strchr(argv[4], 'm') ? AA_EXEC_MMAP : 0;
	allowed = argv + 5;
	printf("%d ", aa_file_perm("file_mmap", &the_profile.label, &file, request, true));
	puts(asked);
	return 0;
}

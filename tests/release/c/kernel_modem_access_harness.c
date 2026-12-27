// Runs the kernel's own code for who reaches the modem (test_release_kernel_modem_access.py):
// uid_is_login_or_app(), sock_qrtr_denied() with its callers sock_sendmsg_nosec() and
// __sys_connect_file(), and binder_radio_denied(), cut out of the patched source into extracted.h,
// with the kernel around them replaced by the few lines they need.
//
//   harness send|connect FAMILY UID EUID NODE LENGTH KERN   → what the call returns; LENGTH of the
//                      address, 0: none; KERN 1: a socket of the kernel's own
//   harness binder UID EUID TO_UID TO_EUID CONTEXT CODE DATA_HEX   → denied or allowed
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/types.h>

typedef uint32_t u32;
typedef uint16_t __le16;
typedef size_t binder_size_t;
typedef struct { uid_t val; } kuid_t;
#define KUIDT_INIT(value) (kuid_t){ value }
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define le16_to_cpu(v) (v)

static uid_t __kuid_val(kuid_t uid) { return uid.val; }
static bool uid_eq(kuid_t a, kuid_t b) { return a.val == b.val; }

/* ---- net/socket.c ---- */
#define PF_QIPCRTR 42
#define likely(c) (c)
#define BUG_ON(c) ((void)(c))
#define EIOCBQUEUED 529
#define INDIRECT_CALL_INET(f, f2, f1, ...) ((f)(__VA_ARGS__))

/* linux/qrtr.h */
struct sockaddr_qrtr { sa_family_t sq_family; u32 sq_node; u32 sq_port; };

struct kernel_msghdr { void *msg_name; int msg_namelen; };
#define msghdr kernel_msghdr
struct file;
struct socket {
	const struct proto_ops *ops;
	struct file *file;
};
struct file { unsigned int f_flags; struct socket *socket; };
struct proto_ops {
	int family;
	int (*connect)(struct socket *sock, struct sockaddr *address, int len, int flags);
	int (*sendmsg)(struct socket *sock, struct msghdr *msg, size_t len);
};
static kuid_t task_uid, task_euid_;

static kuid_t current_uid(void) { return task_uid; }
static kuid_t current_euid(void) { return task_euid_; }
static size_t msg_data_left(struct msghdr *msg) { return 7; }
static struct socket *sock_from_file(struct file *file) { return file->socket; }
static int security_socket_connect(struct socket *sock, struct sockaddr *address, int len) { return 0; }
/* The module, which refuses nobody */
static int family_connect(struct socket *sock, struct sockaddr *address, int len, int flags) { return 0; }
static int family_sendmsg(struct socket *sock, struct msghdr *msg, size_t len) { return len; }

/* ---- drivers/android/binder.c ---- */
struct cred { kuid_t uid, euid; };
struct binder_context { const char *name; };
struct binder_alloc { int unused; };
struct binder_proc { const struct cred *cred; struct binder_context *context; struct binder_alloc alloc; };
struct binder_buffer { size_t data_size; unsigned char data[512]; };
struct binder_transaction { unsigned int code; struct binder_buffer *buffer; };

static int binder_alloc_copy_from_buffer(struct binder_alloc *alloc, void *dest,
					 struct binder_buffer *buffer, binder_size_t offset, size_t bytes)
{
	/* check_buffer(): both must be multiples of 4 */
	if (offset % sizeof(u32) || bytes % sizeof(u32) || offset + bytes > sizeof(buffer->data))
		return -EINVAL;
	memcpy(dest, buffer->data + offset, bytes);
	return 0;
}

#include "extracted.h"

int main(int argc, char **argv)
{
	if (argc == 8 && (!strcmp(argv[1], "send") || !strcmp(argv[1], "connect"))) {
		struct proto_ops ops = { atoi(argv[2]), family_connect, family_sendmsg };
		struct socket sock = { &ops, NULL };
		struct file file = { 0, &sock };
		struct sockaddr_storage address = { 0 };
		struct sockaddr_qrtr *qrtr = (struct sockaddr_qrtr *)&address;
		int len = atoi(argv[6]);
		struct msghdr msg = { len ? &address : NULL, len };

		task_uid.val = strtoul(argv[3], NULL, 10);
		task_euid_.val = strtoul(argv[4], NULL, 10);
		qrtr->sq_family = ops.family;
		qrtr->sq_node = strtoul(argv[5], NULL, 10);
		qrtr->sq_port = 30;
		if (!atoi(argv[7]))
			sock.file = &file;
		printf("%d\n", !strcmp(argv[1], "send") ? sock_sendmsg_nosec(&sock, &msg)
						       : __sys_connect_file(&file, &address, len, 0));
		return 0;
	}
	if (argc == 9 && !strcmp(argv[1], "binder")) {
		struct cred from = { { strtoul(argv[2], NULL, 10) }, { strtoul(argv[3], NULL, 10) } };
		struct cred to = { { strtoul(argv[4], NULL, 10) }, { strtoul(argv[5], NULL, 10) } };
		struct binder_context context = { argv[6] };
		struct binder_proc proc = { &from, &context }, target = { &to, &context };
		static struct binder_buffer buffer;
		struct binder_transaction t = { strtoul(argv[7], NULL, 0), &buffer };

		for (const char *p = argv[8]; p[0] && p[1]; p += 2)
			sscanf(p, "%2hhx", &buffer.data[buffer.data_size++]);
		puts(binder_radio_denied(&proc, &target, &t) ? "denied" : "allowed");
		return 0;
	}
	return 2;
}

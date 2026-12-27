// SPDX-License-Identifier: MIT
/*
 * plinius-fido-nfc: a FIDO key held to the phone shows up like one on USB
 *
 * Firefox, ssh and pam_u2f know FIDO keys on Linux only as hidraw devices. This daemon waits for
 * tags at nfcd (D-Bus, org.sailfishos.nfc), asks each ISO-DEP tag for the FIDO application and,
 * if it has one, creates a HID device through /dev/uhid: the programs speak CTAPHID with it
 * (CTAP 2.2, 11.2), the key gets the same requests as APDUs (11.3). udev, the access per app
 * (pocketarch-appaccess) and the programs treat the device like a key on USB.
 *
 * Taking the key away. The key loses its power and with it what a program negotiated with it:
 * - Before that (only its properties were read) the HID device stays for KEEP_S seconds. A request
 *   in that time waits, telling the program that the key must be touched, until the same key is
 *   back. So the key need not stay at the phone while its PIN is typed.
 * - Once a program has spoken with the key about its PIN (authenticatorClientPIN), the HID device
 *   goes with the key. The program would go on with the key agreement of before, the key could
 *   not decrypt the PIN and would count a wrong one; after eight it locks itself for good.
 * - A key whose properties differ from those before is another key: a new HID device.
 *
 * The tag's lock at nfcd: exclusive while a request runs, so that nothing comes between the parts
 * of a chained APDU, not even nfcd's presence check; in between one that lets the presence check
 * through, which is how nfcd notices that the key is gone. The next lock is always asked for
 * before the one held goes, and nfcd hands its locks out in the order they were asked for: no
 * one who asks after that gets the tag in between. nfcd's D-Bus policy (its patch 0001) gives locks
 * and APDUs only to root and the group nfc-tags: this service, and NFC Lab once the person has
 * entered the PIN for it. Other programs reach the key only through the HID device, where the access
 * per app applies.
 *
 * Nothing of what is exchanged is logged.
 */
#include <errno.h>
#include <fcntl.h>
#include <gio/gio.h>
#include <glib-unix.h>
#include <linux/hid.h>
#include <linux/input.h>
#include <linux/uhid.h>
#include <string.h>
#include <systemd/sd-daemon.h>
#include <unistd.h>

#define NFCD "org.sailfishos.nfc.daemon"
#define ADAPTER_PATH "/nfc0"
#define ADAPTER_IFACE "org.sailfishos.nfc.Adapter"
#define TAG_IFACE "org.sailfishos.nfc.Tag"
#define ISODEP_IFACE "org.sailfishos.nfc.IsoDep"
/* nfcd itself gives an APDU 2.5 s */
#define DBUS_TIMEOUT_MS 10000

#define KEEP_S 60          /* how long the HID device waits for the key to come back */
#define KEEPALIVE_MS 100   /* CTAP 2.2, 11.2.9.1.7; Firefox gives up after 2 s of silence */
#define ASSEMBLE_MS 500    /* a request whose packets stop coming */
#define POLL_MS 100        /* how often a key that is still busy is asked */

/* ----- CTAPHID ----- */

#define REPORT 64
#define MAX_MSG 7609       /* 64 - 7 + 128 * (64 - 5) */
#define CID_BROADCAST 0xffffffffu
#define MAX_CHANNELS 64

enum { HID_PING = 0x01, HID_MSG = 0x03, HID_INIT = 0x06, HID_CBOR = 0x10, HID_CANCEL = 0x11,
       HID_KEEPALIVE = 0x3b, HID_ERROR = 0x3f };
enum { ERR_INVALID_CMD = 0x01, ERR_INVALID_LEN = 0x03, ERR_INVALID_SEQ = 0x04, ERR_MSG_TIMEOUT = 0x05,
       ERR_CHANNEL_BUSY = 0x06, ERR_INVALID_CHANNEL = 0x0b };
enum { CAP_CBOR = 0x04, CAP_NMSG = 0x08 };
enum { STATUS_PROCESSING = 1, STATUS_UPNEEDED = 2 };

/* CTAP2 commands and status codes */
enum { CTAP_GET_INFO = 0x04, CTAP_CLIENT_PIN = 0x06, CTAP_RESET = 0x07 };
enum { CTAP1_ERR_INVALID_COMMAND = 0x01, CTAP2_ERR_KEEPALIVE_CANCEL = 0x2d,
       CTAP2_ERR_USER_ACTION_TIMEOUT = 0x2f, CTAP1_ERR_OTHER = 0x7f };

/* What a key on USB declares: usage page FIDO Alliance, 64 byte reports in and out */
static const guint8 report_descriptor[] = {
    0x06, 0xd0, 0xf1,  /* Usage Page (FIDO Alliance) */
    0x09, 0x01,        /* Usage (U2F HID Authenticator Device) */
    0xa1, 0x01,        /* Collection (Application) */
    0x09, 0x20,        /*   Usage (Input Report Data) */
    0x15, 0x00, 0x26, 0xff, 0x00, 0x75, 0x08, 0x95, REPORT, 0x81, 0x02,
    0x09, 0x21,        /*   Usage (Output Report Data) */
    0x15, 0x00, 0x26, 0xff, 0x00, 0x75, 0x08, 0x95, REPORT, 0x91, 0x02,
    0xc0,
};

/* The request of a program. One at a time, as on a key: others get "channel busy" */
enum { REQ_NONE, REQ_ASSEMBLING, REQ_WAITING, REQ_RUNNING };

static struct {
    int fd;
    gboolean plugged;
    guint32 channels[MAX_CHANNELS];  /* ring of the last ones given out */
    guint n_channels;
    guint32 next_cid;

    int state;
    guint32 cid;
    guint8 cmd;
    guint8 seq;
    guint len, have;
    guint8 data[MAX_MSG];
    gboolean cancelled;
    guint assemble_timer, keepalive_timer, keep_timer;
} hid = { .fd = -1 };

/* ----- The key ----- */

typedef void (*DoneFunc) (gboolean ok, guint sw);

static struct {
    GDBusConnection *bus;
    GHashTable *seen;        /* tags already looked at, as long as nfcd lists them */
    char *tag;               /* the tag being asked or used */
    GCancellable *cancel;    /* ends all calls for that tag */
    gboolean ready;          /* it is a FIDO key and the HID device stands for it */
    gboolean negotiated;     /* a program spoke with it about the PIN since it got power */
    gboolean u2f, cbor;      /* what the HID device offers */
    gboolean knows_u2f;      /* the tag being asked: it named U2F */
    GBytes *info;            /* the properties of the key the HID device stands for */

    /* The exchange that runs: a command in parts, the answer in parts */
    gboolean busy;
    guint8 cla, ins, p1, p2;
    GByteArray *out;
    guint sent;
    GByteArray *in;
    DoneFunc done;
    guint poll_timer;
    guint8 status;           /* for the keepalives: what the key says it waits for */
} key;

static void request_run (void);
static void key_lost (void);

/* ----- uhid ----- */

static gboolean
uhid_write (const struct uhid_event *ev)
{
    if (write (hid.fd, ev, sizeof *ev) == sizeof *ev)
        return TRUE;
    g_warning ("uhid: %s", g_strerror (errno));
    return FALSE;
}

static void
hid_plug (void)
{
    struct uhid_event ev = { .type = UHID_CREATE2 };

    g_strlcpy ((char *) ev.u.create2.name, "FIDO key (NFC)", sizeof ev.u.create2.name);
    g_strlcpy ((char *) ev.u.create2.phys, "nfc", sizeof ev.u.create2.phys);
    memcpy (ev.u.create2.rd_data, report_descriptor, sizeof report_descriptor);
    ev.u.create2.rd_size = sizeof report_descriptor;
    /* libfido2 takes only keys on USB */
    ev.u.create2.bus = BUS_USB;
    hid.plugged = uhid_write (&ev);
    if (hid.plugged)
        g_message ("FIDO key at the phone");
}

static void
request_end (void)
{
    hid.state = REQ_NONE;
    hid.cancelled = FALSE;
    explicit_bzero (hid.data, sizeof hid.data);
    g_clear_handle_id (&hid.assemble_timer, g_source_remove);
    g_clear_handle_id (&hid.keepalive_timer, g_source_remove);
}

static void
hid_unplug (void)
{
    struct uhid_event ev = { .type = UHID_DESTROY };

    g_clear_handle_id (&hid.keep_timer, g_source_remove);
    g_clear_pointer (&key.info, g_bytes_unref);
    request_end ();
    hid.n_channels = 0;
    if (!hid.plugged)
        return;
    hid.plugged = FALSE;
    uhid_write (&ev);
    g_message ("FIDO key gone");
}

static void
send_report (const guint8 *report)
{
    struct uhid_event ev = { .type = UHID_INPUT2 };

    ev.u.input2.size = REPORT;
    memcpy (ev.u.input2.data, report, REPORT);
    uhid_write (&ev);
}

static void
hid_send (guint32 cid, guint8 cmd, const guint8 *data, guint len)
{
    guint8 r[REPORT] = { cid >> 24, cid >> 16, cid >> 8, cid, 0x80 | cmd, len >> 8, len };
    guint n = MIN (len, REPORT - 7);

    if (n)
        memcpy (r + 7, data, n);
    send_report (r);
    for (guint8 seq = 0; n < len; seq++) {
        guint part = MIN (len - n, REPORT - 5);

        memset (r + 4, 0, REPORT - 4);
        r[4] = seq;
        memcpy (r + 5, data + n, part);
        send_report (r);
        n += part;
    }
}

static void
hid_error (guint32 cid, guint8 code)
{
    hid_send (cid, HID_ERROR, &code, 1);
}

/* The answer to the request, which ends it */
static void
request_reply (const guint8 *data, guint len)
{
    guint32 cid = hid.cid;
    guint8 cmd = hid.cmd;

    request_end ();
    hid_send (cid, cmd, data, len);
}

/* An answer that does not come from the key: a CTAP2 status, or for U2F "touch the key" */
static void
request_fail (guint8 ctap_status)
{
    static const guint8 not_satisfied[] = { 0x69, 0x85 };

    if (hid.cmd == HID_CBOR)
        request_reply (&ctap_status, 1);
    else
        request_reply (not_satisfied, sizeof not_satisfied);
}

static gboolean
on_keepalive (gpointer user_data G_GNUC_UNUSED)
{
    guint8 status = hid.state == REQ_RUNNING ? key.status : key.ready ? STATUS_PROCESSING : STATUS_UPNEEDED;

    hid_send (hid.cid, HID_KEEPALIVE, &status, 1);
    return G_SOURCE_CONTINUE;
}

static gboolean
on_keep_timeout (gpointer user_data G_GNUC_UNUSED)
{
    hid.keep_timer = 0;
    if (hid.state == REQ_WAITING)
        request_fail (CTAP2_ERR_USER_ACTION_TIMEOUT);
    hid_unplug ();
    return G_SOURCE_REMOVE;
}

static gboolean
channel_known (guint32 cid)
{
    for (guint i = 0; i < MIN (hid.n_channels, MAX_CHANNELS); i++)
        if (hid.channels[i] == cid)
            return TRUE;
    return FALSE;
}

static void
on_init (guint32 cid, const guint8 *nonce)
{
    guint8 r[17];
    guint32 use = cid;

    if (cid == CID_BROADCAST) {
        do
            use = hid.next_cid++;
        while (use == 0 || use == CID_BROADCAST);
        hid.channels[hid.n_channels++ % MAX_CHANNELS] = use;
    } else if (hid.state != REQ_NONE && hid.cid == cid) {
        /* The program starts over. What the key already works on runs to its end unanswered */
        request_end ();
    }
    memcpy (r, nonce, 8);
    r[8] = use >> 24;
    r[9] = use >> 16;
    r[10] = use >> 8;
    r[11] = use;
    r[12] = 2;  /* CTAPHID protocol version */
    r[13] = r[14] = r[15] = 0;
    r[16] = (key.cbor ? CAP_CBOR : 0) | (key.u2f ? 0 : CAP_NMSG);
    hid_send (cid, HID_INIT, r, sizeof r);
}

static void
request_complete (void)
{
    g_clear_handle_id (&hid.assemble_timer, g_source_remove);
    switch (hid.cmd) {
    case HID_PING:
        /* Not request_reply(), which clears the data first */
        hid_send (hid.cid, HID_PING, hid.data, hid.len);
        request_end ();
        return;
    case HID_CBOR:
    case HID_MSG:
        if (hid.cmd == HID_CBOR ? !key.cbor : !key.u2f)
            break;
        if (hid.len < (hid.cmd == HID_CBOR ? 1u : 4u)) {
            hid_error (hid.cid, ERR_INVALID_LEN);
            request_end ();
            return;
        }
        hid.state = REQ_WAITING;
        hid.keepalive_timer = g_timeout_add (KEEPALIVE_MS, on_keepalive, NULL);
        request_run ();
        return;
    default:
        break;
    }
    hid_error (hid.cid, ERR_INVALID_CMD);
    request_end ();
}

static gboolean
on_assemble_timeout (gpointer user_data G_GNUC_UNUSED)
{
    hid.assemble_timer = 0;
    hid_error (hid.cid, ERR_MSG_TIMEOUT);
    request_end ();
    return G_SOURCE_REMOVE;
}

static void
on_cancel (guint32 cid)
{
    if (hid.cid != cid || hid.cmd != HID_CBOR)
        return;
    if (hid.state == REQ_WAITING)
        request_fail (CTAP2_ERR_KEEPALIVE_CANCEL);
    else if (hid.state == REQ_RUNNING)
        hid.cancelled = TRUE;  /* told to the key when it is asked again, see on_poll() */
}

static void
on_report (const guint8 *r)
{
    guint32 cid = (guint32) r[0] << 24 | r[1] << 16 | r[2] << 8 | r[3];
    guint8 cmd = r[4] & 0x7f;
    guint len = r[5] << 8 | r[6], n;

    if (!(r[4] & 0x80)) {
        /* A further packet; stray ones are ignored (CTAP 2.2, 11.2.5.1) */
        if (hid.state != REQ_ASSEMBLING || hid.cid != cid)
            return;
        if (r[4] != hid.seq) {
            hid_error (cid, ERR_INVALID_SEQ);
            request_end ();
            return;
        }
        hid.seq++;
        n = MIN (hid.len - hid.have, REPORT - 5);
        memcpy (hid.data + hid.have, r + 5, n);
        hid.have += n;
        if (hid.have == hid.len)
            request_complete ();
        return;
    }

    if (cmd == HID_INIT && (cid == CID_BROADCAST || channel_known (cid))) {
        if (len == 8)
            on_init (cid, r + 7);
        else
            hid_error (cid, ERR_INVALID_LEN);
        return;
    }
    if (!channel_known (cid)) {
        hid_error (cid, ERR_INVALID_CHANNEL);
        return;
    }
    if (cmd == HID_CANCEL) {
        on_cancel (cid);
        return;
    }
    if (hid.state != REQ_NONE) {
        if (hid.state == REQ_ASSEMBLING && hid.cid == cid) {
            hid_error (cid, ERR_INVALID_SEQ);
            request_end ();
        } else {
            hid_error (cid, ERR_CHANNEL_BUSY);
        }
        return;
    }
    if (len > MAX_MSG) {
        hid_error (cid, ERR_INVALID_LEN);
        return;
    }
    hid.state = REQ_ASSEMBLING;
    hid.cid = cid;
    hid.cmd = cmd;
    hid.seq = 0;
    hid.len = len;
    hid.have = MIN (len, REPORT - 7);
    memcpy (hid.data, r + 7, hid.have);
    if (hid.have == hid.len)
        request_complete ();
    else
        hid.assemble_timer = g_timeout_add (ASSEMBLE_MS, on_assemble_timeout, NULL);
}

static gboolean
on_uhid (int fd, GIOCondition condition G_GNUC_UNUSED, gpointer loop)
{
    struct uhid_event ev = { 0 };
    ssize_t n = read (fd, &ev, sizeof ev);

    if (n < 0 && (errno == EAGAIN || errno == EINTR))
        return G_SOURCE_CONTINUE;
    if (n <= 0) {
        g_warning ("uhid: %s", n ? g_strerror (errno) : "closed");
        g_main_loop_quit (loop);
        return G_SOURCE_REMOVE;
    }
    if (!hid.plugged)
        return G_SOURCE_CONTINUE;
    switch (ev.type) {
    case UHID_OUTPUT:
        /* hidraw passes the report number (0, there is only one) in front */
        if (ev.u.output.size == REPORT + 1 && ev.u.output.data[0] == 0)
            on_report (ev.u.output.data + 1);
        else if (ev.u.output.size == REPORT)
            on_report (ev.u.output.data);
        break;
    case UHID_CLOSE:
        /* The last program closed it: nobody waits for an answer */
        request_end ();
        hid.n_channels = 0;
        break;
    case UHID_GET_REPORT: {
        struct uhid_event reply = { .type = UHID_GET_REPORT_REPLY };

        reply.u.get_report_reply.id = ev.u.get_report.id;
        reply.u.get_report_reply.err = EIO;
        uhid_write (&reply);
        break;
    }
    case UHID_SET_REPORT: {
        struct uhid_event reply = { .type = UHID_SET_REPORT_REPLY };

        reply.u.set_report_reply.id = ev.u.set_report.id;
        reply.u.set_report_reply.err = EIO;
        uhid_write (&reply);
        break;
    }
    default:
        break;
    }
    return G_SOURCE_CONTINUE;
}

/* ----- D-Bus ----- */

static void
tag_call_full (const char *iface, const char *method, GVariant *params, const char *reply,
               int timeout, GAsyncReadyCallback callback)
{
    g_dbus_connection_call (key.bus, NFCD, key.tag, iface, method, params,
                            reply ? G_VARIANT_TYPE (reply) : NULL, G_DBUS_CALL_FLAGS_NO_AUTO_START,
                            timeout, callback ? key.cancel : NULL, callback, NULL);
}

static void
tag_call (const char *iface, const char *method, GVariant *params, const char *reply,
          GAsyncReadyCallback callback)
{
    tag_call_full (iface, method, params, reply, DBUS_TIMEOUT_MS, callback);
}

/* The tag for us alone, once other programs are done with it. Without a time limit: nfcd would
 * still give us the lock after one. It ends with the tag. */
static void
tag_lock (GAsyncReadyCallback callback)
{
    tag_call_full (TAG_IFACE, "Acquire", g_variant_new ("(b)", TRUE), "()", G_MAXINT, callback);
}

/* The result of tag_call(). *gone: the tag changed meanwhile, nothing may be touched */
static GVariant *
tag_result (GObject *bus, GAsyncResult *res, gboolean *gone)
{
    g_autoptr(GError) error = NULL;
    GVariant *v = g_dbus_connection_call_finish (G_DBUS_CONNECTION (bus), res, &error);

    *gone = g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED);
    if (error && !*gone)
        g_debug ("nfcd: %s", error->message);
    return v;
}

/* ----- APDUs ----- */

#define SW_OK 0x9000
#define APDU_PART 240      /* as libfido2; every key must take commands in parts */

static void exchange_step (void);

static void
exchange_end (gboolean ok, guint sw)
{
    DoneFunc done = key.done;

    key.busy = FALSE;
    key.done = NULL;
    done (ok, sw);
}

static void
on_transmit (GObject *bus, GAsyncResult *res, gpointer user_data G_GNUC_UNUSED)
{
    gboolean gone;
    g_autoptr(GVariant) reply = tag_result (bus, res, &gone);
    g_autoptr(GVariant) data = NULL;
    const guint8 *bytes;
    gsize len;
    guint8 sw1, sw2;

    if (gone)
        return;
    if (!reply) {
        exchange_end (FALSE, 0);
        return;
    }
    g_variant_get (reply, "(@ayyy)", &data, &sw1, &sw2);
    if (key.sent < key.out->len) {
        /* A part was taken, the next one; anything else ends the command */
        if (sw1 == 0x90 && sw2 == 0)
            exchange_step ();
        else
            exchange_end (TRUE, sw1 << 8 | sw2);
        return;
    }
    bytes = g_variant_get_fixed_array (data, &len, 1);
    if (key.in->len + len > MAX_MSG - 2) {
        exchange_end (FALSE, 0);
        return;
    }
    g_byte_array_append (key.in, bytes, len);
    if (sw1 == 0x61)
        /* More of the answer; for CTAP2 in the class of its commands, as libfido2 asks */
        tag_call (ISODEP_IFACE, "Transmit",
                  g_variant_new ("(yyyy@ayu)", key.cla & 0x80, 0xc0, 0, 0,
                                 g_variant_new_fixed_array (G_VARIANT_TYPE_BYTE, NULL, 0, 1),
                                 sw2 ? sw2 : 256),
                  "(ayyy)", on_transmit);
    else
        exchange_end (TRUE, sw1 << 8 | sw2);
}

/* The next part of the command; short APDUs, all but the last marked as chained */
static void
exchange_step (void)
{
    guint n = MIN (key.out->len - key.sent, APDU_PART);
    gboolean last = key.sent + n == key.out->len;
    GVariant *data = g_variant_new_fixed_array (G_VARIANT_TYPE_BYTE, key.out->data + key.sent, n, 1);

    key.sent += n;
    tag_call (ISODEP_IFACE, "Transmit",
              g_variant_new ("(yyyy@ayu)", key.cla | (last ? 0 : 0x10), key.ins, key.p1, key.p2, data,
                             last ? 256 : 0),
              "(ayyy)", on_transmit);
}

static void
exchange (guint8 cla, guint8 ins, guint8 p1, guint8 p2, const guint8 *data, guint len, DoneFunc done)
{
    key.busy = TRUE;
    key.cla = cla;
    key.ins = ins;
    key.p1 = p1;
    key.p2 = p2;
    key.sent = 0;
    key.done = done;
    g_byte_array_set_size (key.out, 0);
    if (len)
        g_byte_array_append (key.out, data, len);
    g_byte_array_set_size (key.in, 0);
    exchange_step ();
}

/* A CTAP2 command: NFCCTAP_MSG. P1 0x80: we ask again when the key is not done yet (0x9100) */
static void
exchange_cbor (const guint8 *data, guint len, DoneFunc done)
{
    exchange (0x80, 0x10, 0x80, 0x00, data, len, done);
}

/* ----- The request at the key ----- */

/* FALSE: the program gave up (or a new request already waits) while the key works */
static gboolean
request_is_current (void)
{
    return hid.state == REQ_RUNNING;
}

/* Done with the key for now: nfcd may check its presence again, the next request may come */
static void
key_rest (void)
{
    tag_call (TAG_IFACE, "Acquire2", g_variant_new ("(b)", TRUE), NULL, NULL);
    tag_call (TAG_IFACE, "Release", NULL, NULL, NULL);
    request_run ();
}

/* nfcd got no answer. It looks for the key anew, and a key still there appears as a new tag */
static void
key_failed (void)
{
    tag_call (TAG_IFACE, "Deactivate", NULL, NULL, NULL);
    key_lost ();
}

static void on_cbor_done (gboolean ok, guint sw);

static gboolean
on_poll (gpointer user_data G_GNUC_UNUSED)
{
    /* P1 0x11: the program cancelled, or is gone */
    guint8 p1 = hid.cancelled || !request_is_current () ? 0x11 : 0x00;

    key.poll_timer = 0;
    exchange (0x80, 0x11, p1, 0x00, NULL, 0, on_cbor_done);
    return G_SOURCE_REMOVE;
}

static void
on_cbor_done (gboolean ok, guint sw)
{
    if (!ok) {
        key_failed ();
        return;
    }
    if (sw == 0x9100) {
        key.status = key.in->len && key.in->data[0] == STATUS_UPNEEDED ? STATUS_UPNEEDED : STATUS_PROCESSING;
        key.busy = TRUE;
        key.poll_timer = g_timeout_add (POLL_MS, on_poll, NULL);
        return;
    }
    if (request_is_current ()) {
        if (sw == SW_OK && key.in->len)
            request_reply (key.in->data, key.in->len);
        else
            request_fail (sw == 0x6d00 ? CTAP1_ERR_INVALID_COMMAND : CTAP1_ERR_OTHER);
    }
    key_rest ();
}

static void
on_msg_done (gboolean ok, guint sw)
{
    guint8 trailer[2] = { sw >> 8, sw };

    if (!ok) {
        key_failed ();
        return;
    }
    g_byte_array_append (key.in, trailer, 2);
    if (request_is_current ())
        request_reply (key.in->data, key.in->len);
    key_rest ();
}

/* A U2F request is an APDU already, over HID with lengths of three bytes. FALSE: it is not one */
static gboolean
apdu_data (const guint8 *apdu, guint len, guint *offset, guint *data_len)
{
    *offset = *data_len = 0;
    if (len <= 5)
        return TRUE;  /* no data, perhaps the length of the answer */
    if (apdu[4] != 0) {
        *offset = 5;
        *data_len = apdu[4];
    } else if (len == 7) {
        return TRUE;  /* only the length of the answer */
    } else if (len > 7) {
        *offset = 7;
        *data_len = apdu[5] << 8 | apdu[6];
    } else {
        return FALSE;
    }
    return *offset + *data_len <= len;
}

static void
on_request_locked (GObject *bus, GAsyncResult *res, gpointer user_data G_GNUC_UNUSED)
{
    gboolean gone;
    g_autoptr(GVariant) reply = tag_result (bus, res, &gone);

    if (gone)
        return;
    key.busy = FALSE;
    if (!reply) {
        key_failed ();
        return;
    }
    /* The program may have given up while the lock was not ours yet */
    if (!request_is_current ()) {
        key_rest ();
        return;
    }
    if (hid.cmd == HID_CBOR) {
        if (hid.data[0] == CTAP_CLIENT_PIN)
            key.negotiated = TRUE;
        exchange_cbor (hid.data, hid.len, on_cbor_done);
    } else {
        static const guint8 wrong_length[] = { 0x67, 0x00 };
        guint offset, len;

        if (apdu_data (hid.data, hid.len, &offset, &len)) {
            exchange (hid.data[0], hid.data[1], hid.data[2], hid.data[3], hid.data + offset, len, on_msg_done);
        } else {
            request_reply (wrong_length, sizeof wrong_length);
            key_rest ();
        }
    }
}

/* Gives the waiting request to the key, as soon as there is one and it is idle */
static void
request_run (void)
{
    if (hid.state != REQ_WAITING || !key.ready || key.busy)
        return;
    hid.state = REQ_RUNNING;
    key.busy = TRUE;
    key.status = STATUS_PROCESSING;
    /* nfcd queues the new lock behind the old one, which then goes */
    tag_lock (on_request_locked);
    tag_call (TAG_IFACE, "Release2", NULL, NULL, NULL);
}

/* ----- Tags ----- */

static void
tag_forget (void)
{
    g_cancellable_cancel (key.cancel);
    g_clear_object (&key.cancel);
    g_clear_pointer (&key.tag, g_free);
    g_clear_handle_id (&key.poll_timer, g_source_remove);
    key.busy = FALSE;
    key.ready = FALSE;
    key.done = NULL;
}

/* The key is gone, or has to be found anew: without power it forgot everything */
static void
key_lost (void)
{
    gboolean was_ready = key.ready;

    tag_forget ();
    if (!was_ready)
        return;
    /* A reset that may have happened is not repeated either */
    if (key.negotiated || (hid.state == REQ_RUNNING && hid.cmd == HID_CBOR && hid.data[0] == CTAP_RESET)) {
        hid_unplug ();
        return;
    }
    if (hid.state == REQ_RUNNING) {
        if (hid.cancelled)
            request_fail (CTAP2_ERR_KEEPALIVE_CANCEL);
        else
            hid.state = REQ_WAITING;
    }
    hid.keep_timer = g_timeout_add_seconds (KEEP_S, on_keep_timeout, NULL);
}

/* A FIDO key. info: its answer to authenticatorGetInfo, NULL for one that only knows U2F */
static void
key_found (GBytes *info)
{
    g_autoptr(GBytes) now = info ? info : g_bytes_new_static ("", 0);

    g_clear_handle_id (&hid.keep_timer, g_source_remove);
    if (hid.plugged && !(key.info && g_bytes_equal (key.info, now)))
        hid_unplug ();
    g_clear_pointer (&key.info, g_bytes_unref);
    key.info = g_steal_pointer (&now);
    key.cbor = info != NULL;
    key.u2f = key.knows_u2f;
    key.negotiated = FALSE;
    key.ready = TRUE;
    if (!hid.plugged)
        hid_plug ();
    key_rest ();
}

/* Not a FIDO key: others may have the tag */
static void
tag_release (void)
{
    tag_call (TAG_IFACE, "Release", NULL, NULL, NULL);
    tag_forget ();
}

static void
on_info (gboolean ok, guint sw)
{
    if (ok && sw == SW_OK && key.in->len > 1 && key.in->data[0] == 0)
        key_found (g_bytes_new (key.in->data, key.in->len));
    else if (ok && key.knows_u2f)
        key_found (NULL);
    else
        tag_release ();
}

static void
on_selected (gboolean ok, guint sw)
{
    static const guint8 get_info = CTAP_GET_INFO;

    /* "U2F_V2": U2F and perhaps CTAP2, "FIDO_2_0": only CTAP2 (CTAP 2.2, 11.3.3) */
    key.knows_u2f = ok && sw == SW_OK && key.in->len == 6 && memcmp (key.in->data, "U2F_V2", 6) == 0;
    if (key.knows_u2f ||
        (ok && sw == SW_OK && key.in->len == 8 && memcmp (key.in->data, "FIDO_2_0", 8) == 0))
        exchange_cbor (&get_info, 1, on_info);
    else
        tag_release ();
}

static void
on_tag_locked (GObject *bus, GAsyncResult *res, gpointer user_data G_GNUC_UNUSED)
{
    static const guint8 aid[] = { 0xa0, 0x00, 0x00, 0x06, 0x47, 0x2f, 0x00, 0x01 };
    gboolean gone;
    g_autoptr(GVariant) reply = tag_result (bus, res, &gone);

    if (gone)
        return;
    if (reply)
        exchange (0x00, 0xa4, 0x04, 0x00, aid, sizeof aid, on_selected);
    else
        tag_release ();
}

static void
on_interfaces (GObject *bus, GAsyncResult *res, gpointer user_data G_GNUC_UNUSED)
{
    gboolean gone;
    g_autoptr(GVariant) reply = tag_result (bus, res, &gone);
    g_autofree const char **ifaces = NULL;

    if (gone)
        return;
    if (reply)
        g_variant_get (reply, "(^a&s)", &ifaces);
    if (ifaces && g_strv_contains (ifaces, ISODEP_IFACE))
        tag_lock (on_tag_locked);
    else
        tag_forget ();
}

/* What nfcd lists now; NULL: nothing, nfcd is gone */
static void
tags_update (const char *const *tags)
{
    static const char *const none[] = { NULL };
    GHashTableIter iter;
    gpointer path;

    tags = tags ? tags : none;
    if (key.tag && !g_strv_contains (tags, key.tag))
        key_lost ();
    g_hash_table_iter_init (&iter, key.seen);
    while (g_hash_table_iter_next (&iter, &path, NULL))
        if (!g_strv_contains (tags, path))
            g_hash_table_iter_remove (&iter);
    for (; !key.tag && *tags; tags++) {
        if (!g_hash_table_add (key.seen, g_strdup (*tags)))
            continue;
        key.tag = g_strdup (*tags);
        key.cancel = g_cancellable_new ();
        /* nfcd answers once it has read the tag itself */
        tag_call (TAG_IFACE, "GetInterfaces", NULL, "(as)", on_interfaces);
    }
}

static void
on_tags_changed (GDBusConnection *bus G_GNUC_UNUSED, const char *sender G_GNUC_UNUSED,
                 const char *path G_GNUC_UNUSED, const char *iface G_GNUC_UNUSED,
                 const char *signal G_GNUC_UNUSED, GVariant *params, gpointer user_data G_GNUC_UNUSED)
{
    g_autofree const char **tags = NULL;

    if (!g_variant_is_of_type (params, G_VARIANT_TYPE ("(ao)")))
        return;
    g_variant_get (params, "(^a&o)", &tags);
    tags_update (tags);
}

static void
on_tags (GObject *bus, GAsyncResult *res, gpointer user_data G_GNUC_UNUSED)
{
    g_autoptr(GVariant) reply = g_dbus_connection_call_finish (G_DBUS_CONNECTION (bus), res, NULL);

    /* No adapter yet: TagsChanged comes later all the same */
    if (reply)
        on_tags_changed (NULL, NULL, NULL, NULL, NULL, reply, NULL);
}

static void
on_nfcd (GDBusConnection *bus, const char *name, const char *owner G_GNUC_UNUSED,
         gpointer user_data G_GNUC_UNUSED)
{
    g_dbus_connection_call (bus, name, ADAPTER_PATH, ADAPTER_IFACE, "GetTags", NULL, G_VARIANT_TYPE ("(ao)"),
                            G_DBUS_CALL_FLAGS_NO_AUTO_START, DBUS_TIMEOUT_MS, NULL, on_tags, NULL);
}

static void
on_nfcd_gone (GDBusConnection *bus, const char *name G_GNUC_UNUSED, gpointer loop)
{
    tags_update (NULL);
    if (!bus)
        g_main_loop_quit (loop);
}

/* /dev/uhid comes open from systemd (OpenFile=), so the service needs no access to it */
static int
uhid_open (void)
{
    if (sd_listen_fds (1) == 1)
        return SD_LISTEN_FDS_START;
    return open ("/dev/uhid", O_RDWR | O_CLOEXEC);
}

static gboolean
on_signal (gpointer loop)
{
    g_main_loop_quit (loop);
    return G_SOURCE_CONTINUE;
}

int
main (void)
{
    g_autoptr(GMainLoop) loop = g_main_loop_new (NULL, FALSE);
    g_autoptr(GError) error = NULL;

    hid.fd = uhid_open ();
    if (hid.fd < 0 || !g_unix_set_fd_nonblocking (hid.fd, TRUE, NULL)) {
        g_printerr ("Cannot open uhid: %s\n", g_strerror (errno));
        return 1;
    }
    key.bus = g_bus_get_sync (G_BUS_TYPE_SYSTEM, NULL, &error);
    if (!key.bus) {
        g_printerr ("%s\n", error->message);
        return 1;
    }
    /* on_nfcd_gone() ends the daemon when the bus goes */
    g_dbus_connection_set_exit_on_close (key.bus, FALSE);
    hid.next_cid = g_random_int ();
    key.seen = g_hash_table_new_full (g_str_hash, g_str_equal, g_free, NULL);
    key.out = g_byte_array_new ();
    key.in = g_byte_array_new ();

    g_unix_signal_add (SIGTERM, on_signal, loop);
    g_unix_signal_add (SIGINT, on_signal, loop);
    g_unix_fd_add (hid.fd, G_IO_IN | G_IO_HUP | G_IO_ERR, on_uhid, loop);
    g_dbus_connection_signal_subscribe (key.bus, NFCD, ADAPTER_IFACE, "TagsChanged", NULL, NULL,
                                        G_DBUS_SIGNAL_FLAGS_NONE, on_tags_changed, NULL, NULL);
    g_bus_watch_name_on_connection (key.bus, NFCD, G_BUS_NAME_WATCHER_FLAGS_NONE, on_nfcd, on_nfcd_gone,
                                    loop, NULL);
    g_main_loop_run (loop);
    hid_unplug ();
    return 0;
}

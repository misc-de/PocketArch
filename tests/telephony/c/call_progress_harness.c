/*
 * What the call progress patches add, cut out of the prepared sources by
 * test_call_progress.py (progress.inc), with the few types and calls it needs:
 * each run takes its steps from the command line and prints what goes out.
 */
#include <glib.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define DBG(...) ((void)0)

/* ext-mtk */
typedef struct mtk_ims_call {
    guint ringback_call;
} MtkImsCall;
typedef enum {
    CALL_INFO_MSG_TYPE_ALERT = 2 /* the others as the test passes them */
} CallInfoMsgType;
enum { SIGNAL_CALL_RINGBACK_TONE, SIGNAL_COUNT };
static guint mtk_ims_call_signals[SIGNAL_COUNT];
#define g_signal_emit(obj, id, detail, play) \
    ((void)(obj), (void)(id), printf("tone %s\n", (play) ? "on" : "off"))

/* ext-qti; a reader whose next parcelable is what the test gave */
typedef struct {
    const void* data;
    gsize size;
} GBinderReader;

static
const void*
gbinder_reader_read_parcelable(
    GBinderReader* reader,
    gsize* size)
{
    if (reader->data) {
        *size = reader->size;
    }
    return reader->data;
}

/* oFono */
#define OFONO_VOICECALL_MANAGER_INTERFACE "org.ofono.VoiceCallManager"
#define DBUS_TYPE_BOOLEAN 'b'
#define DBUS_TYPE_INVALID 0
typedef int ofono_bool_t;
struct ofono_voicecall {
    void *vc_agent;
    void *atom;
};
#define ofono_dbus_get_connection() NULL
#define __ofono_atom_get_path(atom) ((void)(atom), "/ril_0")
#define g_dbus_emit_signal(conn, path, iface, name, type, value, end) \
    printf("%s %s.%s %c %d\n", path, iface, name, type, *(value))
#define voicecall_agent_ringback_tone(agent, play) printf("agent %d\n", play)

#include "progress.inc"

int main(int argc, char** argv)
{
    MtkImsCall mtk = { 0 };

    for (int i = 1; i < argc; i++) {
        g_auto(GStrv) a = g_strsplit(argv[i], ",", 0);

        if (!strcmp(a[0], "mtk")) { /* call id, message, in-band tone */
            mtk_ims_call_update_ringback(&mtk, atoi(a[1]), atoi(a[2]), atoi(a[3]));
        } else if (!strcmp(a[0], "qti")) { /* bytes of the parcelable, cause */
            gint32 parcel[3] = { atoi(a[2]), -1, -1 };
            GBinderReader reader = { atoi(a[1]) ? parcel : NULL, atoi(a[1]) };
            gint32 cause = qti_radio_ext_aidl_read_fail_cause(&reader);

            printf("cause %d %s\n", cause, qti_ims_call_disconnect_reason(cause) ==
                BINDER_EXT_CALL_DISCONNECT_BUSY ? "busy" : "unknown");
        } else if (!strcmp(a[0], "ofono")) { /* tone, an agent is registered */
            struct ofono_voicecall vc = { atoi(a[2]) ? &vc : NULL, NULL };

            ofono_voicecall_ringback_tone_notify(&vc, atoi(a[1]));
        }
    }
    return 0;
}

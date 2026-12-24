#!/usr/bin/env python3
"""Receive the modem monitor's traps (MediaTek md_monitor) through libgbinder.

md_monitor (vendor.mediatek.hardware.mdmonitor.IMDMonitorService) passes the modem's
monitor frames (EM messages, ICD events and records) to a callback that a client
registers under a server name. md_monitor_ctrl creates the session, subscribes and
binds the session to that name (--set-trap-receiver sessionId=S servername=NAME); this
tool registers the callback as "<S><NAME>" and prints every delivery as hex.

Usage: mdm-trap.py SESSION_ID NAME SECONDS
"""
import ctypes as C
import struct
import sys
import time

SERVICE = b'vendor.mediatek.hardware.mdmonitor.IMDMonitorService'
CALLBACK = b'vendor.mediatek.hardware.mdmonitor.IMDMonitorClientCallback'
REGISTER_TRAP_CALLBACK = 2      # registerTrapCallback(String, IMDMonitorClientCallback)
MCP_RECEIVER = 1                # IMDMonitorClientCallback.MCPReceiver(byte[]) -> boolean
STABILITY_VENDOR = 0x03

P = C.c_void_p
HANDLER = C.CFUNCTYPE(P, P, P, C.c_uint, C.c_uint, C.POINTER(C.c_int), P)


def load():
    gb = C.CDLL('libgbinder.so.1')
    for name, res, args in [
            ('gbinder_servicemanager_new', P, [C.c_char_p]),
            ('gbinder_servicemanager_get_service_sync', P, [P, C.c_char_p, C.POINTER(C.c_int)]),
            ('gbinder_servicemanager_new_local_object', P, [P, C.c_char_p, HANDLER, P]),
            ('gbinder_client_new', P, [P, C.c_char_p]),
            ('gbinder_client_new_request2', P, [P, C.c_uint32]),
            ('gbinder_client_transact_sync_reply', P, [P, C.c_uint32, P, C.POINTER(C.c_int)]),
            ('gbinder_local_request_init_writer', None, [P, P]),
            ('gbinder_local_object_new_reply', P, [P]),
            ('gbinder_local_reply_init_writer', None, [P, P]),
            ('gbinder_local_object_set_stability', None, [P, C.c_int]),
            ('gbinder_writer_append_int32', None, [P, C.c_int32]),
            ('gbinder_writer_append_string16', None, [P, C.c_char_p]),
            ('gbinder_writer_append_local_object', None, [P, P]),
            ('gbinder_remote_request_init_reader', None, [P, P]),
            ('gbinder_reader_get_data', P, [P, C.POINTER(C.c_size_t)])]:
        f = getattr(gb, name)
        f.restype = res
        f.argtypes = args
    return gb


def strip_header(raw):
    """Drop the AIDL request header: strict mode, work source, stability, descriptor."""
    n = struct.unpack_from('<i', raw, 12)[0]
    return raw[16 + (2 * n + 2 + 3) // 4 * 4:]


def byte_array(raw):
    """An AIDL byte[]: int32 length (-1 for null), then the bytes."""
    n = struct.unpack_from('<i', raw, 0)[0]
    return b'' if n < 0 else raw[4:4 + n]


def main(argv):
    if len(argv) != 4:
        sys.exit(__doc__.strip())
    session, name, seconds = argv[1], argv[2], float(argv[3])
    gb = load()
    st = C.c_int()
    sm = gb.gbinder_servicemanager_new(b'/dev/binder')
    remote = gb.gbinder_servicemanager_get_service_sync(sm, SERVICE + b'/default', C.byref(st))
    if not remote:
        sys.exit('md_monitor not found (%d); start it with setprop ctl.start md_monitor'
                 % st.value)
    client = gb.gbinder_client_new(remote, SERVICE)

    def on_call(obj, req, code, flags, status, user):
        reader = C.create_string_buffer(64)
        gb.gbinder_remote_request_init_reader(req, reader)
        size = C.c_size_t()
        data = gb.gbinder_reader_get_data(reader, C.byref(size))
        raw = strip_header(C.string_at(data, size.value))
        if code == MCP_RECEIVER:
            blob = byte_array(raw)
            print('%.3f %d %s' % (time.time(), len(blob), blob.hex()), flush=True)
        reply = gb.gbinder_local_object_new_reply(obj)
        writer = C.create_string_buffer(128)
        gb.gbinder_local_reply_init_writer(reply, writer)
        gb.gbinder_writer_append_int32(writer, 0)       # status: no exception
        gb.gbinder_writer_append_int32(writer, 1)       # boolean true
        status[0] = 0
        return reply

    handler = HANDLER(on_call)
    local = gb.gbinder_servicemanager_new_local_object(sm, CALLBACK, handler, None)
    gb.gbinder_local_object_set_stability(local, STABILITY_VENDOR)
    writer = C.create_string_buffer(128)
    r = gb.gbinder_client_new_request2(client, REGISTER_TRAP_CALLBACK)
    gb.gbinder_local_request_init_writer(r, writer)
    gb.gbinder_writer_append_string16(writer, (session + name).encode())
    gb.gbinder_writer_append_local_object(writer, local)
    gb.gbinder_client_transact_sync_reply(client, REGISTER_TRAP_CALLBACK, r, C.byref(st))
    print('registerTrapCallback %s%s status=%d' % (session, name, st.value), flush=True)
    gl = C.CDLL('libglib-2.0.so.0')
    gl.g_main_context_iteration.argtypes = [P, C.c_int]
    end = time.time() + seconds
    while time.time() < end:
        gl.g_main_context_iteration(None, 0)
        time.sleep(0.01)


if __name__ == '__main__':
    main(sys.argv)

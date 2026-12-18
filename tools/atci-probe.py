#!/usr/bin/env python3
"""Send AT commands to the MediaTek modem through the RIL's ATCI channel (libgbinder).

Registers IAtciResponse/IAtciIndication with IMtkRadioExModem.setResponseFunctionsForAtci and
sends each command with sendAtciRequest, printing what comes back. Reading commands such as
AT+EIWLCFGGET="name" (the modem's Wi-Fi calling policy) are what it is meant for.

An answer can arrive twice over: a bare acknowledgement on the response channel and the text on
the indication channel. Both channels answer with the same transaction code, so which object the
callback came in on is what tells them apart; everything that arrives within WAIT is printed.

Usage: atci-probe.py [--slot slot1] COMMAND ...
  e.g. atci-probe.py 'AT+EIWLCFGGET="ipol_location_enable"'
"""
import ctypes as C
import struct
import sys
import time

MODEM = b'vendor.mediatek.hardware.mtkradioex.modem.IMtkRadioExModem'
RESP = b'vendor.mediatek.hardware.mtkradioex.atci.IAtciResponse'
IND = b'vendor.mediatek.hardware.mtkradioex.atci.IAtciIndication'
SEND_ATCI_REQUEST = 8           # doc/mtkradioex-aidl-codes.txt, IMtkRadioExModem
SET_RESPONSE_FUNCTIONS_FOR_ATCI = 29
# sendAtciResponse and atciInd are each the first method of their interface
CALLBACK_CODE = 1
CLIENT_ID = 0                   # the clientId of sendAtciRequest; ATCI takes 0, IMS takes 1
STABILITY_VENDOR = 0x03
WAIT = 5.0                      # seconds to wait for each answer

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
            ('gbinder_client_transact_sync_oneway', C.c_int, [P, C.c_uint32, P]),
            ('gbinder_local_request_init_writer', None, [P, P]),
            ('gbinder_writer_append_int32', None, [P, C.c_int32]),
            ('gbinder_writer_append_byte_array', None, [P, C.c_void_p, C.c_int32]),
            ('gbinder_writer_append_local_object', None, [P, P]),
            ('gbinder_local_object_set_stability', None, [P, C.c_int]),
            ('gbinder_remote_request_init_reader', None, [P, P]),
            ('gbinder_reader_get_data', P, [P, C.POINTER(C.c_size_t)])]:
        f = getattr(gb, name)
        f.restype = res
        f.argtypes = args
    gl = C.CDLL('libglib-2.0.so.0')
    gl.g_main_context_iteration.argtypes = [P, C.c_int]
    return gb, gl


def payload(raw):
    """The arguments of an AIDL call: after strict mode, work source, 'TSYS' and descriptor."""
    if len(raw) < 16:
        return b''
    n = struct.unpack_from('<i', raw, 12)[0]
    return raw[16 + (2 * n + 2 + 3) // 4 * 4:]


def answer(args):
    """sendAtciResponse(RadioResponseInfo, byte[]): (error, text) or None."""
    if len(args) < 24:
        return None
    # RadioResponseInfo parcelable: non-null marker, size, type, serial, error
    size = struct.unpack_from('<i', args, 4)[0]
    error = struct.unpack_from('<i', args, 16)[0]
    o = 4 + size
    if size < 0 or o + 4 > len(args):   # a size that leads nowhere: the error alone
        return error, ''
    n = struct.unpack_from('<i', args, o)[0]
    data = args[o + 4:o + 4 + n] if n > 0 else b''
    return error, data.decode('utf-8', 'replace')


def indication(args):
    """atciInd(RadioIndicationType, byte[]): the modem's text, or None."""
    if len(args) < 8:
        return None
    n = struct.unpack_from('<i', args, 4)[0]
    return args[8:8 + n].decode('utf-8', 'replace') if n > 0 else ''


def one_line(text):
    """The modem answers over several lines; one command, one line of output."""
    return text.strip().replace('\r\n', ' | ')


def report(cmd, on_response, code, args):
    """One callback as a line, and whether it carried the modem's text."""
    if code == CALLBACK_CODE:
        if on_response:
            res = answer(args)
            if res is not None:
                return '%s -> error %d: %s' % (cmd, res[0], one_line(res[1])), bool(res[1])
        else:
            text = indication(args)
            if text:
                return '%s -> %s' % (cmd, one_line(text)), True
    return '%s -> callback %d: %s' % (cmd, code, args.hex()), False


def main(argv):
    slot = 'slot1'
    if argv[:1] in (['-h'], ['--help']):
        print(__doc__.strip())
        return
    if argv[:1] == ['--slot']:
        if len(argv) < 2:
            sys.exit(__doc__)
        slot, argv = argv[1], argv[2:]
    if not argv:
        sys.exit(__doc__)
    gb, gl = load()
    got = []

    def on_call(obj, req, code, flags, status, user):
        reader = C.create_string_buffer(64)   # GBinderReader is six pointers
        gb.gbinder_remote_request_init_reader(req, reader)
        size = C.c_size_t()
        data = gb.gbinder_reader_get_data(reader, C.byref(size))
        # The object says which channel it is: both use the same transaction code
        got.append((obj, code, payload(C.string_at(data, size.value))))
        status[0] = 0
        return None

    cb = HANDLER(on_call)
    st = C.c_int()
    sm = gb.gbinder_servicemanager_new(b'/dev/binder')
    remote = gb.gbinder_servicemanager_get_service_sync(sm, MODEM + b'/' + slot.encode(),
                                                        C.byref(st))
    if not remote:
        sys.exit('IMtkRadioExModem/%s not found (%d)' % (slot, st.value))
    client = gb.gbinder_client_new(remote, MODEM)
    resp = gb.gbinder_servicemanager_new_local_object(sm, RESP, cb, None)
    ind = gb.gbinder_servicemanager_new_local_object(sm, IND, cb, None)
    for o in (resp, ind):
        gb.gbinder_local_object_set_stability(o, STABILITY_VENDOR)
    writer = C.create_string_buffer(128)
    r = gb.gbinder_client_new_request2(client, SET_RESPONSE_FUNCTIONS_FOR_ATCI)
    gb.gbinder_local_request_init_writer(r, writer)
    gb.gbinder_writer_append_local_object(writer, resp)
    gb.gbinder_writer_append_local_object(writer, ind)
    gb.gbinder_client_transact_sync_reply(client, SET_RESPONSE_FUNCTIONS_FOR_ATCI, r, C.byref(st))
    if st.value:
        sys.exit('setResponseFunctionsForAtci failed (%d)' % st.value)

    serial = 940000
    for cmd in argv:
        serial += 1
        line = cmd.encode() + b'\r'
        buf = C.create_string_buffer(line, len(line))
        r = gb.gbinder_client_new_request2(client, SEND_ATCI_REQUEST)
        gb.gbinder_local_request_init_writer(r, writer)
        gb.gbinder_writer_append_int32(writer, serial)
        gb.gbinder_writer_append_byte_array(writer, buf, len(line))
        gb.gbinder_writer_append_int32(writer, CLIENT_ID)
        del got[:]      # before sending: an answer that comes early is an answer too
        gb.gbinder_client_transact_sync_oneway(client, SEND_ATCI_REQUEST, r)
        # Everything that arrives in the window is printed, until the text is among it: an
        # acknowledgement without text is usually followed by the answer itself
        end = time.time() + WAIT
        shown, answered = 0, False
        while not answered and time.time() < end:
            gl.g_main_context_iteration(None, 0)
            while shown < len(got):
                obj, code, args = got[shown]
                shown += 1
                line, has_text = report(cmd, obj == resp, code, args)
                print(line, flush=True)
                answered = answered or has_text
            if not answered:
                time.sleep(0.02)
        if not shown:
            print('%s -> no answer' % cmd, flush=True)


if __name__ == '__main__':
    main(sys.argv[1:])

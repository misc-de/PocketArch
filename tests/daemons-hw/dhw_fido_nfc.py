# A FIDO key as an NFC tag and nfcd around it, for test_dhw_fido_nfc.py: the key speaks CTAP2 and
# U2F as APDUs with real cryptography (so that libfido2's tools accept it), loses its PIN session
# when it leaves the field and counts wrong PINs like a real one; nfcd is its D-Bus side as
# plinius-fido-nfc uses it, with the rules of its tag locks.

import hashlib
import hmac
import os
import struct
import threading
import warnings

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

FIDO_AID = bytes.fromhex("a0000006472f0001")


# ---- The CBOR that CTAP2 uses ----

def cbor(v):
    def head(major, n):
        if n < 24:
            return bytes([major << 5 | n])
        if n < 256:
            return bytes([major << 5 | 24, n])
        return bytes([major << 5 | 25]) + struct.pack(">H", n)
    if v is True or v is False:
        return b"\xf5" if v else b"\xf4"
    if isinstance(v, int):
        return head(0, v) if v >= 0 else head(1, -1 - v)
    if isinstance(v, bytes):
        return head(2, len(v)) + v
    if isinstance(v, str):
        return head(3, len(v.encode())) + v.encode()
    if isinstance(v, list):
        return head(4, len(v)) + b"".join(map(cbor, v))
    items = sorted((cbor(k), cbor(x)) for k, x in v.items())
    return head(5, len(v)) + b"".join(k + x for k, x in items)


def uncbor(data):
    def item(i):
        major, n = data[i] >> 5, data[i] & 31
        i += 1
        if major == 7:
            return n == 21, i
        if n >= 24:
            size = 1 << (n - 24)
            n, i = int.from_bytes(data[i:i + size], "big"), i + size
        if major == 0:
            return n, i
        if major == 1:
            return -1 - n, i
        if major in (2, 3):
            raw = data[i:i + n]
            return (raw if major == 2 else raw.decode()), i + n
        if major == 4:
            out = []
            for _ in range(n):
                v, i = item(i)
                out.append(v)
            return out, i
        out = {}
        for _ in range(n):
            k, i = item(i)
            out[k], i = item(i)
        return out, i
    return item(0)[0]


class Key:
    """The key. Attributes a test sets: busy (answers "not done" that many times, touch: it wants
    a touch), broken (it does not answer the next APDUs), extra (bytes that lengthen its info)"""

    def __init__(self, *, u2f=True, ctap2=True, fido=True, aaguid=b"plinius-testkey!", extra=b""):
        self.u2f, self.ctap2, self.fido, self.aaguid, self.extra = u2f, ctap2, fido, aaguid, extra
        self.pin_hash = None
        self.retries = 8
        self.credentials = {}
        self.busy = 0
        self.status = 2
        self.broken = 0
        self.commands = []       # CTAP2 command bytes and U2F instructions it was asked to run
        self.max_part = 0        # the longest command data in one APDU
        self.cancelled = False
        self.power_up()

    def power_up(self):
        self.selected = False
        self.agreement = ec.generate_private_key(ec.SECP256R1())
        self.pin_token = os.urandom(32)
        self.chain = b""
        self.rest = b""
        self.pending = None

    # ---- APDUs ----

    def apdu(self, cla, ins, p1, p2, data, le):
        """(data, SW)"""
        self.max_part = max(self.max_part, len(data))
        if cla & 0x10:
            self.chain += data
            return b"", 0x9000
        data, self.chain = self.chain + data, b""
        if ins == 0xC0:
            return self.part()
        if (cla, ins) == (0x00, 0xA4):
            if not self.fido or data != FIDO_AID:
                return b"", 0x6A82
            self.selected = True
            return (b"U2F_V2" if self.u2f else b"FIDO_2_0"), 0x9000
        if not self.selected:
            return b"", 0x6D00
        if cla == 0x80 and ins == 0x10 and self.ctap2:
            if self.busy and data[0] != 4:
                assert p1 == 0x80
                self.pending = data
                self.busy -= 1
                return bytes([self.status]), 0x9100
            return self.answer(self.ctap(data))
        if cla == 0x80 and ins == 0x11 and self.pending:
            if p1 == 0x11:
                self.pending, self.busy, self.cancelled = None, 0, True
                return b"\x2d", 0x9000
            if self.busy:
                self.busy -= 1
                return bytes([self.status]), 0x9100
            data, self.pending = self.pending, None
            return self.answer(self.ctap(data))
        if cla == 0x00 and self.u2f:
            self.commands.append(("u2f", ins, p1, data))
            if ins == 0x03:
                return b"U2F_V2", 0x9000
            if ins == 0x01:
                return self.answer(b"registered" * 70)
            if ins == 0x02:
                return b"", 0x6985
        return b"", 0x6D00

    def answer(self, data):
        self.rest = data
        return self.part()

    def part(self):
        out, self.rest = self.rest[:256], self.rest[256:]
        return out, (0x6100 | min(len(self.rest), 256) & 0xFF) if self.rest else 0x9000

    # ---- CTAP2 ----

    def ctap(self, request):
        cmd, args = request[0], uncbor(request[1:]) if len(request) > 1 else {}
        self.commands.append(cmd)
        out = {0x01: self.make_credential, 0x02: self.get_assertion, 0x04: self.get_info,
               0x06: self.client_pin}.get(cmd, lambda a: 0x01)(args)
        if isinstance(out, int):
            return bytes([out])
        return b"\x00" + (cbor(out) if out else b"")

    def get_info(self, _):
        info = {1: ["U2F_V2", "FIDO_2_0"] if self.u2f else ["FIDO_2_0"], 3: self.aaguid,
                4: {"rk": False, "up": True, "clientPin": self.pin_hash is not None}, 5: 1200, 6: [1]}
        if self.extra:
            info[2] = ["x" * 20] * (len(self.extra) // 20)
        return info

    def shared(self, peer):
        n = ec.EllipticCurvePublicNumbers(int.from_bytes(peer[-2], "big"), int.from_bytes(peer[-3], "big"),
                                          ec.SECP256R1())
        return hashlib.sha256(self.agreement.exchange(ec.ECDH(), n.public_key())).digest()

    @staticmethod
    def aes(secret, data, encrypt):
        c = Cipher(algorithms.AES(secret), modes.CBC(bytes(16)))
        c = c.encryptor() if encrypt else c.decryptor()
        return c.update(data) + c.finalize()

    def cose(self, public, alg):
        n = public.public_numbers()
        return {1: 2, 3: alg, -1: 1, -2: n.x.to_bytes(32, "big"), -3: n.y.to_bytes(32, "big")}

    def client_pin(self, a):
        sub = a[2]
        if sub == 1:
            return {3: self.retries}
        if sub == 2:
            return {1: self.cose(self.agreement.public_key(), -25)}
        if sub not in (3, 5):
            return 0x3E
        if self.retries == 0:
            return 0x32
        secret = self.shared(a[3])
        if sub == 3:
            if hmac.new(secret, a[5], "sha256").digest()[:16] != a[4]:
                return 0x33
            pin = self.aes(secret, a[5], False).rstrip(b"\0")
            self.pin_hash = hashlib.sha256(pin).digest()[:16]
            return {}
        if self.aes(secret, a[6], False) != self.pin_hash:
            self.retries -= 1
            self.agreement = ec.generate_private_key(ec.SECP256R1())
            return 0x31
        self.retries = 8
        return {2: self.aes(secret, self.pin_token, True)}

    def verified(self, client_data_hash, auth):
        """Flags UP (and UV), or the error"""
        if auth is None:
            return 0x01
        if hmac.new(self.pin_token, client_data_hash, "sha256").digest()[:16] != auth:
            return None
        return 0x05

    def make_credential(self, a):
        flags = self.verified(a[1], a.get(8))
        if flags is None:
            return 0x33
        private = ec.generate_private_key(ec.SECP256R1())
        cred = os.urandom(32)
        self.credentials[cred] = private
        auth_data = (hashlib.sha256(a[2]["id"].encode()).digest() + bytes([flags | 0x40]) + bytes(4)
                     + self.aaguid + struct.pack(">H", len(cred)) + cred
                     + cbor(self.cose(private.public_key(), -7)))
        sig = private.sign(auth_data + a[1], ec.ECDSA(hashes.SHA256()))
        return {1: "packed", 2: auth_data, 3: {"alg": -7, "sig": sig}}

    def get_assertion(self, a):
        flags = self.verified(a[2], a.get(6))
        if flags is None:
            return 0x33
        for c in a.get(3, []):
            if c["id"] in self.credentials:
                break
        else:
            return 0x2E
        if a.get(5, {}).get("up") is False:
            flags &= ~1
        auth_data = hashlib.sha256(a[1].encode()).digest() + bytes([flags]) + bytes(4)
        sig = self.credentials[c["id"]].sign(auth_data + a[2], ec.ECDSA(hashes.SHA256()))
        return {1: {"id": c["id"], "type": "public-key"}, 2: auth_data, 3: sig}

    def public_pem(self, cred):
        return self.credentials[cred].public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)


# ---- nfcd ----

ADAPTER_XML = """<node><interface name="org.sailfishos.nfc.Adapter">
<method name="GetTags"><arg name="tags" type="ao" direction="out"/></method>
<signal name="TagsChanged"><arg name="tags" type="ao"/></signal></interface></node>"""
TAG_XML = """<node><interface name="org.sailfishos.nfc.Tag">
<method name="GetInterfaces"><arg type="as" direction="out"/></method>
<method name="Acquire"><arg type="b" direction="in"/></method><method name="Release"/>
<method name="Acquire2"><arg type="b" direction="in"/></method><method name="Release2"/>
<method name="Deactivate"/></interface></node>"""
ISODEP_XML = """<node><interface name="org.sailfishos.nfc.IsoDep"><method name="Transmit">
<arg type="y" direction="in"/><arg type="y" direction="in"/><arg type="y" direction="in"/>
<arg type="y" direction="in"/><arg type="ay" direction="in"/><arg type="u" direction="in"/>
<arg type="ay" direction="out"/><arg type="y" direction="out"/><arg type="y" direction="out"/>
</method></interface></node>"""


class FakeNfcd:
    """nfcd with one adapter. tap() and lift() hold a key to it and take it away; Deactivate makes
    a tag that is still there appear anew, as the real one does."""

    def __init__(self, bus):
        from gi.repository import Gio, GLib
        self.Gio, self.GLib, self.bus = Gio, GLib, bus
        self.n = 0
        self.key = self.path = None
        self.isodep = True
        self.lock = None             # (sender, shared) as nfcd holds it
        self.waiters = []            # [sender, shared, invocation]
        self.unlocked_apdus = 0      # APDUs outside an exclusive lock
        self.deactivated = 0
        self.hold = False            # keep answers to Transmit back
        self.held = []
        self.ctx = GLib.MainContext.new()
        self.loop = GLib.MainLoop.new(self.ctx, False)
        ready = threading.Event()

        def thread():
            self.ctx.push_thread_default()
            self.conn = bus.connect()
            self.register("/nfc0", ADAPTER_XML, self.on_adapter)
            self.own()
            ready.set()
            self.loop.run()
            self.ctx.pop_thread_default()

        self.thread = threading.Thread(target=thread, daemon=True)
        self.thread.start()
        assert ready.wait(10)

    def own(self, method="RequestName", args=("(su)", ("org.sailfishos.nfc.daemon", 0))):
        self.conn.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                            method, self.GLib.Variant(*args), None, self.Gio.DBusCallFlags.NONE, 5000, None)

    def register(self, path, xml, handler):
        info = self.Gio.DBusNodeInfo.new_for_xml(xml).interfaces[0]
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            return self.conn.register_object(path, info, handler, None, None)

    def do(self, fn):
        """fn in nfcd's thread, waited for"""
        done = threading.Event()
        out = []

        def call():
            out.append(fn())
            self.conn.flush_sync(None)
            done.set()
            return False
        self.ctx.invoke_full(0, call)
        assert done.wait(10)
        return out[0]

    def tags(self):
        return self.GLib.Variant("(ao)", ([self.path] if self.path else [],))

    def announce(self):
        self.conn.emit_signal(None, "/nfc0", "org.sailfishos.nfc.Adapter", "TagsChanged", self.tags())

    def appear(self):
        self.n += 1
        self.path = f"/nfc0/tag{self.n}"
        self.key.power_up()
        self.ids = [self.register(self.path, TAG_XML, self.on_tag)]
        if self.isodep:
            self.ids.append(self.register(self.path, ISODEP_XML, self.on_isodep))
        self.announce()

    def vanish(self):
        if not self.path:
            return
        for i in self.ids:
            self.conn.unregister_object(i)
        self.path, self.lock, self.waiters = None, None, []
        for inv in self.held:
            self.fail(inv)
        self.held = []
        self.announce()

    def tap(self, key):
        self.do(lambda: (setattr(self, "key", key), self.appear()))

    def lift(self):
        self.do(lambda: (self.vanish(), setattr(self, "key", None)))

    def restart(self):
        self.do(lambda: self.own("ReleaseName", ("(s)", ("org.sailfishos.nfc.daemon",))))
        self.do(lambda: (self.vanish(), self.own()))

    def release_held(self):
        def go():
            self.hold = False
            held, self.held = self.held, []
            for inv in held:
                self.transmit(inv)
        self.do(go)

    @staticmethod
    def fail(inv):
        inv.return_dbus_error("org.sailfishos.nfc.Error.Failed", "APDU command failed")

    def on_adapter(self, _c, _s, _p, _i, _m, _a, inv):
        inv.return_value(self.tags())

    def grant(self):
        if self.lock is None and self.waiters:
            sender, shared, inv = self.waiters.pop(0)
            self.lock = (sender, shared)
            inv.return_value(None)

    def on_tag(self, _c, sender, _p, _i, method, _a, inv):
        if method == "GetInterfaces":
            ifaces = ["org.sailfishos.nfc.Tag"] + (["org.sailfishos.nfc.IsoDep"] if self.isodep else [])
            inv.return_value(self.GLib.Variant("(as)", (ifaces,)))
        elif method.startswith("Acquire"):
            self.waiters.append([sender, method == "Acquire2", inv])
            self.grant()
        elif method.startswith("Release"):
            if self.lock != (sender, method == "Release2"):
                inv.return_dbus_error("org.sailfishos.nfc.Error.NotFound", "Not locked")
                return
            self.lock = None
            inv.return_value(None)
            self.grant()
        else:
            inv.return_value(None)
            self.deactivated += 1
            self.vanish()
            self.appear()

    def on_isodep(self, _c, sender, _p, _i, _m, _a, inv):
        if self.lock != (sender, False):
            self.unlocked_apdus += 1
        if self.hold:
            self.held.append(inv)
        else:
            self.transmit(inv)

    def transmit(self, inv):
        if self.key.broken:
            self.key.broken -= 1
            self.fail(inv)
            return
        cla, ins, p1, p2, data, le = inv.get_parameters().unpack()
        out, sw = self.key.apdu(cla, ins, p1, p2, bytes(data), le)
        inv.return_value(self.GLib.Variant("(ayyy)", (out, sw >> 8, sw & 0xFF)))

    def close(self):
        self.ctx.invoke_full(0, lambda: (self.conn.close_sync(None), self.loop.quit(), False)[-1])
        self.thread.join(10)

# The way to the modem past ofono2mm's question (doc/confinement.md#the-modem-past-ofono), closed in
# both kernels: nothing sent to the modem's node on AF_QIPCRTR (0003) and no binder transaction to
# the radio HALs (0004) for login accounts and apps. The code under test is the kernel's own, cut out of the patched source
# (the commit's tarball next to the PKGBUILD, tools/kernel-source.sh; without it the tests are
# skipped) and run in a harness; how binder_transaction() uses its part is read from the source.

import errno
import re
import struct
import subprocess
import tarfile
from pathlib import Path

import pytest

from conftest import PKG, compile_c

pytestmark = pytest.mark.slow

HARNESS = Path(__file__).parent / "c" / "kernel_modem_access_harness.c"
UIDGID, SOCKET, BINDER = "include/linux/uidgid.h", "net/socket.c", "drivers/android/binder.c"
# Read by the tests of the AppArmor patches, which share the fixture below
AUDIT = {"security/apparmor/audit.c", "security/apparmor/include/audit.h"}
# and by the test of patch 0008
HCI = {"include/net/bluetooth/hci.h"}
AF_INET, AF_NETLINK, AF_QIPCRTR = 2, 16, 42
# Nodes on QRTR: the modem, the phone itself (its name service and the protection domain mapper), the
# audio DSP, everyone
MODEM, PHONE, ADSP, BROADCAST = 0, 1, 5, 0xffffffff
ADDRESS = 12  # sizeof(struct sockaddr_qrtr)

RADIO, SYSTEM = 1001, 1000
# The first user, the last id plinius-add-user gives, systemd-homed's, subordinate ids of a user
# namespace (/etc/subuid), an app of Waydroid
PEOPLE = [32011, 32999, 60001, 100000, 165535, 10123]
# root, container services, vendor ids, a system account, DynamicUser= services, nobody
SERVICES = [0, 1000, 1001, 2906, 5121, 9999, 971, 61184, 65519, 65534]

AUDIO = "vendor.qti.hardware.radio.am.IQcRilAudio"
MESSAGING = "android.hardware.radio.messaging.IRadioMessaging"


def patches(kpkg):
    r = subprocess.run(["bash", "-c", '. ./PKGBUILD; printf "%s\\n" "${source[@]}"'], cwd=kpkg,
                       check=True, capture_output=True, text=True)
    return [kpkg / s for s in r.stdout.splitlines() if s.endswith(".patch")]


@pytest.fixture(scope="module", params=["plinius-kernel", "ctwo-kernel"])
def tree(request, tmp_path_factory):
    """The files the patches touch, patched as prepare() does."""
    kpkg = PKG / request.param
    commit = re.search(r"^_kcommit=(\S+)$", (kpkg / "PKGBUILD").read_text(), re.M).group(1)
    tarball = kpkg / f"plinius-kernel-{commit}.tar.gz"
    if not tarball.is_file():
        pytest.skip("no kernel source: the tarball of tools/kernel-source.sh is not there")
    files = {f for p in patches(kpkg) for f in re.findall(r"^\+\+\+ b/(\S+)$", p.read_text(), re.M)}
    files |= {UIDGID, SOCKET, BINDER} | AUDIT | HCI
    new = tmp_path_factory.mktemp(request.param)
    with tarfile.open(tarball) as tar:
        for member in tar:
            rel = member.name.partition("/")[2]
            if member.isfile() and rel in files:
                out = new / rel
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(tar.extractfile(member).read())
    for p in patches(kpkg):
        subprocess.run(["patch", "-d", str(new), "-Np1", "-F0", "--no-backup-if-mismatch", "-i",
                        str(p)], check=True, capture_output=True)
    return new


def definition(src, name):
    """The whole definition of a function."""
    m = re.search(rf"^[a-z][\w *]*\b{name}\([^;{{]*\)\n\{{\n.*?^\}}\n", src, re.M | re.S)
    assert m, f"no definition of {name}"
    return m.group(0)


@pytest.fixture(scope="module")
def run(tree, tmp_path_factory):
    uidgid, socket, binder = ((tree / f).read_text() for f in (UIDGID, SOCKET, BINDER))
    work = tmp_path_factory.mktemp("harness")
    (work / "extracted.h").write_text("\n".join([
        definition(uidgid, "uid_is_login_or_app"),
        *re.findall(r"^#define QRTR_NODE_MODEM\b.*$", socket, re.M),
        definition(socket, "sock_qrtr_denied"),
        definition(socket, "sock_sendmsg_nosec"),
        definition(socket, "__sys_connect_file"),
        *re.findall(r"^#define BINDER_(?:RADIO_UID|LAST_CALL|AIDL_NAME_OFFSET)\b.*$", binder, re.M),
        definition(binder, "binder_radio_denied")]))
    program = compile_c(work / "harness", [HARNESS], flags=["-I", str(work)])

    def call(*args):
        r = subprocess.run([str(program), *map(str, args)], capture_output=True, text=True,
                           timeout=10)
        assert r.returncode == 0, r.stderr
        return r.stdout.strip()
    return call


def aidl(name, *, header=b"TSYS"):
    """The start of an AIDL call's data: policy, work source, header, then the name as a String16."""
    return (struct.pack("<ii", 0x42000004, -1) + header + struct.pack("<i", len(name))
            + name.encode("utf-16-le") + bytes(2 if len(name) % 2 else 4) + bytes(8))


# ---------------------------------------------------------------- QRTR (0003)

DENIED = str(-errno.EACCES)
DONE = {"send": "7", "connect": "0"}


def qrtr(run, how, uid, node, *, euid=None, family=AF_QIPCRTR, length=ADDRESS, kern=0):
    return run(how, family, uid, uid if euid is None else euid, node, length, kern)


@pytest.mark.parametrize("how", ["send", "connect"])
@pytest.mark.parametrize("uid", PEOPLE)
def test_people_and_apps_send_nothing_to_the_modem(run, uid, how):
    assert qrtr(run, how, uid, MODEM) == DENIED


@pytest.mark.parametrize("how", ["send", "connect"])
@pytest.mark.parametrize("uid", SERVICES)
def test_services_reach_the_modem(run, uid, how):
    # The container's RIL and IMS daemons, sm8635-xtra (a system account)
    assert qrtr(run, how, uid, MODEM) == DONE[how]


@pytest.mark.parametrize("node", [PHONE, ADSP, BROADCAST])
@pytest.mark.parametrize("how", ["send", "connect"])
def test_the_audio_hal_in_the_session_finds_the_dsps_services(run, node, how):
    # audio-hal-bridge loads the vendor's HAL as the person: libpdmapper asks the name service and the
    # protection domain mapper on the phone's node, libpdnotifier the audio DSP. Refused, gsl_init()
    # fails and the phone is silent
    assert qrtr(run, how, 32011, node) == DONE[how]


def test_opening_a_qrtr_socket_is_refused_to_nobody(tree):
    # libqmi_cci takes any refusal but EAFNOSUPPORT for a failure, and the audio HAL gives up
    source = (tree / SOCKET).read_text()
    assert "qrtr" not in definition(source, "__sock_create").lower()


def test_a_changed_effective_or_real_uid_does_not_help(run):
    assert qrtr(run, "send", 32011, MODEM, euid=971) == DENIED
    assert qrtr(run, "send", 971, MODEM, euid=32011) == DENIED


def test_the_kernels_own_qrtr_sockets_stay(run):
    # The vendor's QMI drivers (kernel_sendmsg), whoever is the current task
    assert qrtr(run, "send", 32011, MODEM, kern=1) == DONE["send"]


def test_only_qrtr_addresses_are_read(run):
    for family in (AF_INET, AF_NETLINK):
        assert qrtr(run, "send", 32011, MODEM, family=family) == DONE["send"]
        assert qrtr(run, "connect", 32011, MODEM, family=family) == DONE["connect"]
    # No address: a connected socket, whose connect() was asked; one too short the module refuses
    for length in (0, ADDRESS - 1):
        assert qrtr(run, "send", 32011, MODEM, length=length) == DONE["send"]


def test_every_way_to_send_and_connect_passes_the_check(tree):
    source = (tree / SOCKET).read_text()
    # sendto, sendmsg, sendmmsg (also for an address it had before), write, splice and io_uring
    assert re.findall(r"^.*->ops->sendmsg\b.*$", source, re.M) == [
        "\tret = INDIRECT_CALL_INET(sock->ops->sendmsg, inet6_sendmsg,"]
    body = definition(source, "sock_sendmsg_nosec")
    assert body.index("sock_qrtr_denied(") < body.index("sock->ops->sendmsg")
    # connect() and io_uring's; the other caller is kernel_connect(), for sockets of the kernel
    assert source.count("sock->ops->connect(") == 2
    assert "sock->ops->connect(" in definition(source, "kernel_connect")
    assert "__sys_connect_file(" in definition(source, "__sys_connect")


# ---------------------------------------------------------------- binder (0004)

def binder(run, uid, name=MESSAGING, *, to=RADIO, context="binder", code=1, euid=None, data=None):
    return run("binder", uid, uid if euid is None else euid, to, to, context, code,
               (aidl(name) if data is None else data).hex())


@pytest.mark.parametrize("context", ["binder", "hwbinder", "vndbinder"])
@pytest.mark.parametrize("uid", PEOPLE)
def test_people_and_apps_cannot_call_the_radio_hals(run, uid, context):
    assert binder(run, uid, context=context) == "denied"


@pytest.mark.parametrize("uid", SERVICES)
def test_services_can_call_the_radio_hals(run, uid):
    # oFono and the container (aid_radio), ofono2mm and wifi-calling-bridge (root)
    assert binder(run, uid) == "allowed"


@pytest.mark.parametrize("to", [0, SYSTEM, 1005, 1002, 1013, 1027, 1047, 32011])
def test_every_other_hal_stays_open_to_the_session(run, to):
    # Graphics, audio, camera, NNAPI, the service manager itself, a process of the person's own
    assert binder(run, 32011, "android.hardware.graphics.allocator.IAllocator", to=to) == "allowed"


def test_either_uid_of_sender_and_target_counts(run):
    assert binder(run, 971, euid=32011) == "denied"
    assert binder(run, 32011, euid=971) == "denied"
    data = aidl(MESSAGING).hex()
    assert run("binder", 32011, 32011, RADIO, 0, "binder", 1, data) == "denied"
    assert run("binder", 32011, 32011, 0, RADIO, "binder", 1, data) == "denied"


@pytest.mark.parametrize("context", ["anbox-binder", "anbox-hwbinder", "anbox-vndbinder"])
def test_waydroids_own_phone_process_stays_reachable(run, context):
    # com.android.phone runs as 1001 there too, and apps ask it (TelephonyManager)
    assert binder(run, 10123, "com.android.internal.telephony.ITelephony", context=context) == "allowed"


@pytest.mark.parametrize("name", [AUDIO, AUDIO + "Response"])
@pytest.mark.parametrize("code", [1, 2, 0x00ffffff, 0x00fffffe])
def test_the_audio_bridge_gets_the_parameters_of_a_call(run, name, code):
    # audio-hal-bridge in the person's session: setRequestInterface, its answers, the version
    assert binder(run, 32011, name, code=code) == "allowed"


def test_the_bridges_interface_is_the_one_left_open(tree):
    bridge = (PKG / "audio-hal-bridge" / "qcril-audio.c").read_text()
    package = re.search(r'^#define AM_PACKAGE "(\S+)"$', bridge, re.M).group(1)
    called = re.findall(r'^#define (?:AUDIO|RESPONSE)_IFACE AM_PACKAGE "(\w+)"$', bridge, re.M)
    allowed = re.search(r'allowed\[\] = "(\S+)";', (tree / BINDER).read_text()).group(1)
    assert called == ["IQcRilAudio", "IQcRilAudioResponse"]
    assert all((package + name).startswith(allowed) for name in called)
    # Whole up to the package's end: no other package of qcril's begins so
    assert allowed == package + "I"


@pytest.mark.parametrize("code", [0, 0x01000000, 0x5f444d50, 0x5f504e47, 0x5f434d44, 0xffffffff])
def test_libbinders_own_codes_are_refused(run, code):
    # dump, ping, shell command: libbinder does not compare the name for them
    assert binder(run, 32011, AUDIO, code=code) == "denied"


def test_only_a_name_where_libbinder_reads_it_counts(run):
    good = aidl(AUDIO)
    assert binder(run, 32011, data=good) == "allowed"
    # Elsewhere in the data, as HIDL's C string, cut off, empty
    assert binder(run, 32011, data=aidl(MESSAGING) + good) == "denied"
    assert binder(run, 32011, data=good[4:]) == "denied"
    assert binder(run, 32011, data=AUDIO.encode() + bytes(80)) == "denied"
    assert binder(run, 32011, data=good[:16 + 2 * 28]) == "denied"
    assert binder(run, 32011, data=b"") == "denied"
    # A neighbour of the package
    assert binder(run, 32011, "vendor.qti.hardware.radio.ims.IImsRadio") == "denied"
    assert binder(run, 32011, "vendor.qti.hardware.radio.amx.IOther") == "denied"


def test_binder_transaction_asks_once_the_data_can_no_longer_change(tree):
    body = definition((tree / BINDER).read_text(), "binder_transaction")
    check = body.index("if (!reply && binder_radio_denied(proc, target_proc, t)) {")
    assert body.count("binder_radio_denied(") == 1
    refusal = body[check:body.index("\n\t}\n", check)]
    assert "return_error = BR_FAILED_REPLY;" in refusal and "return_error_param = -EPERM;" in refusal
    # The way out that frees the target's buffer with what it holds
    assert refusal.rstrip().endswith("goto err_copy_data_failed;")
    # After the last write to the buffer from the sender's memory, before the target gets it
    assert body.rindex("binder_alloc_copy_user_to_buffer(") < check
    assert body.rindex("binder_do_deferred_txn_copies(") < check
    for handed_over in ("binder_enqueue_thread_work_ilocked(target_thread, &t->work)",
                        "binder_proc_transaction(t,"):
        assert check < body.index(handed_over)


def test_the_sender_is_judged_by_who_opened_the_device(tree):
    src = (tree / BINDER).read_text()
    assert "proc->cred = get_cred(filp->f_cred);" in definition(src, "binder_open")
    denied = definition(src, "binder_radio_denied")
    assert "*from = proc->cred, *to = target_proc->cred;" in denied

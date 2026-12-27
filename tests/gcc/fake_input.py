# The phone's input devices as sysfs shows them (/sys/class/input), for the panels that ask
# cc-plinius-device.c whether the phone has an assistant button (test_gcc_device.py,
# test_gcc_assistant.py, test_gcc_ai.py).

from pathlib import Path

HOST, USB, BLUETOOTH = 0x19, 0x03, 0x05
# capabilities/key: power and volume of a phone, the same with KEY_ASSISTANT (583), KEY_VOICECOMMAND (582)
KEYS = "1c000000000000 0"
ASSISTANT_KEYS = "80 0 0 0 0 0 0 0 1c000000000000 0"
VOICE_KEYS = "40 0 0 0 0 0 0 0 1c000000000000 0"


def input_device(directory, name, keys=KEYS, bus=HOST):
    """An input device of the directory; None for keys or bus leaves that file out."""
    device = Path(directory) / name
    (device / "id").mkdir(parents=True)
    (device / "capabilities").mkdir()
    if bus is not None:
        (device / "id" / "bustype").write_text(f"{bus:04x}\n")
    if keys is not None:
        (device / "capabilities" / "key").write_text(keys + "\n")
    return device


def replace_input_class(variable):
    """For build_panel's replacements: the directory comes from this environment variable, the
    other files cc-plinius-device.c reads are the program's own."""
    own = [(f'"{path}"', f'"{{root}}{path}"') for path in ("/usr/share/plinius/device.conf", "/proc/device-tree")]
    return {"cc-plinius-device.c": own + [('#define INPUT_CLASS "/sys/class/input"',
                                           f'#define INPUT_CLASS (g_getenv ("{variable}"))')]}

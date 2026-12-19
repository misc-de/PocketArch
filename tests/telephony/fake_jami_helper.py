#!/usr/bin/env python3
# A stand-in for pocketarch-securecall-jami (jami-helper.cpp), for test_securecall_jami.py.
#   fake_jami_helper.py DIR create   prints $FAKE_JAMI_IDENTITY, ends with $FAKE_JAMI_STATUS
#   fake_jami_helper.py DIR          logs every line of stdin to $FAKE_JAMI_LOG and answers with
#                                    the lines $FAKE_JAMI_REPLIES (JSON) holds for the whole line or
#                                    its first word. "EXIT N" ends it, "CLOSE" closes its input.
import json
import os
import sys
import time


def log(text):
    with open(os.environ["FAKE_JAMI_LOG"], "a") as f:
        f.write(text + "\n")


if len(sys.argv) > 2:
    log(f"create {sys.argv[1]}")
    print(os.environ.get("FAKE_JAMI_IDENTITY", ""), flush=True)
    sys.exit(int(os.environ.get("FAKE_JAMI_STATUS", "0")))

replies = json.loads(os.environ.get("FAKE_JAMI_REPLIES", "{}"))
log(f"run {sys.argv[1]}")
for line in sys.stdin:
    line = line.rstrip("\n")
    log(line)
    for out in replies.get(line, replies.get(line.split()[0], [])):
        if out.startswith("EXIT"):
            sys.exit(int(out.split()[1]))
        if out == "CLOSE":
            os.close(0)
            time.sleep(1)
            sys.exit(0)
        # In two pieces: lines may come in parts
        sys.stdout.write(out[:5])
        sys.stdout.flush()
        sys.stdout.write(out[5:] + "\n")
        sys.stdout.flush()
log("eof")

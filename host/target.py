"""Run one Leash trial on the QNX target over ssh: start the system, set a chaos mode, record the kernel trace, stop,
bring the trace home and decode it. Used by the calibration, the fuzzer and the demo."""
from __future__ import annotations

import os
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
TRACES = os.path.join(ROOT, "traces")
SSH_KEY = os.environ.get("LEASH_KEY", os.path.join(ROOT, "..", "vm", "jb_key"))
TARGET = os.environ.get("LEASH_TARGET", "root@127.0.0.1")
PORT = os.environ.get("LEASH_PORT", "2222")
OPTS = ["-q", "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR",
        "-i", SSH_KEY]
BINS = ["armd", "leashd", "pilot", "keeper", "leashtap"]

TRIAL = r'''
cd /tmp/leash; slay -f keeper pilot leashd armd tracelogger >/dev/null 2>&1; sleep 0.2
LEASH_MON_PRIO={mon_prio} ./armd > armd.log 2>&1 & sleep 0.3; ./leashd > leashd.log 2>&1 & sleep 0.3; ./keeper ./pilot > keeper.log 2>&1 &
sleep {warmup}
echo "chaos {chaos}" > /dev/leash
sleep 0.2
tracelogger -w -n 0 -s {secs} -F1 -F2 -f /tmp/leash/{name}.kev >/dev/null
cat /dev/leash
slay -f keeper pilot leashd armd >/dev/null 2>&1; sleep 0.3; cat armd.log keeper.log | grep -v running
'''


def ssh(cmd: str, timeout: int = 120) -> str:
    r = subprocess.run(["ssh", "-n", *OPTS, "-p", PORT, TARGET, cmd], capture_output=True, text=True, timeout=timeout)
    return r.stdout


def deploy() -> None:
    """Copy the programs to the target. They go to new names first and are renamed into place, so a binary that is
    still exiting (text busy) doesn't make the copy fail."""
    ssh("mkdir -p /tmp/leash/new; slay -f leashtap keeper pilot leashd armd >/dev/null 2>&1; true")
    subprocess.run(["scp", "-O", *OPTS, "-P", PORT, *[os.path.join(ROOT, "target", b) for b in BINS],
                    f"{TARGET}:/tmp/leash/new/"], check=True, capture_output=True)
    ssh("cd /tmp/leash; for b in " + " ".join(BINS) + "; do mv -f new/$b $b; done")


def trial(name: str, chaos: str = "none", secs: float = 2.0, warmup: float = 1.0, mon_prio: int = 30) -> tuple[str, str]:
    """Returns (path to the decoded trace, target output)."""
    os.makedirs(TRACES, exist_ok=True)
    out = ssh(TRIAL.format(chaos=chaos, secs=secs, warmup=warmup, name=name, mon_prio=mon_prio),
              timeout=int(60 + secs * 3))
    kev = os.path.join(TRACES, f"{name}.kev")
    subprocess.run(["scp", "-O", *OPTS, "-P", PORT, f"{TARGET}:/tmp/leash/{name}.kev", kev], check=True,
                   capture_output=True)
    txt = kev[:-4] + ".txt"
    for attempt in range(2):                       # traceprinter occasionally fails on a truncated buffer: retry once
        with open(txt, "w") as f:
            if subprocess.run(["traceprinter", "-f", kev], stdout=f).returncode == 0:
                break
    else:
        raise RuntimeError(f"traceprinter failed on {kev}")
    os.remove(kev)
    ssh(f"rm -f /tmp/leash/{name}.kev /data/var/dumper/pilot*.core; sync")   # /data is only 63 MB
    return txt, out

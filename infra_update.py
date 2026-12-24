"""Servers: the morning update (infrastructure.update).

Runs after the daily check (infra.py) has been mailed, on every host that answered it:

1. Cleanup, only what is safe to remove: the systemd journal trimmed to `journal_max`, date-stamped
   rotated logs of `log_days` or older removed (newer ones of 1 MB or more compressed), compressed
   logs older than 30 days removed, the system's own age rules for /tmp and /var/tmp
   (`systemd-tmpfiles --clean`), the package cache, and what earlier update runs left behind.
   A log file that a process still has open is kept.
2. The update, as a detached systemd job on the host, so a dropped SSH connection (OpenSSH itself
   being replaced) does not stop it: the package cache is bind-mounted onto `cache_dir` when that is
   a filesystem of its own, firmware first, `dnf -y update`, then Ksplice (`uptrack-upgrade -y`, or
   `ksplice -y kernel upgrade`, and `ksplice -y user upgrade` when user-space updates are waiting).
   Never a reboot, never a service restart of its own.
3. A read-only look afterwards: how the job ended, Ksplice, units that failed since, the default
   boot entry and free space.

Then the check runs again, and a second mail says what was done and what is still waiting.

Rules, each learned on a real host:
- no package transaction with less than `min_free_mb` free on / after cleanup, or `min_free_mb` +
  `extra_free_mb_without_cache_dir` when the cache cannot be moved off / (an install script can
  refresh repository data into the cache, more than a gigabyte);
- with less than `min_boot_mb` free on /boot, only when every new kernel replaces an old one in the
  same transaction;
- hosts named in `production` go last, one at a time, in that order; one is held when a host of the
  same Oracle Linux major version failed earlier in the run.
"""

from __future__ import annotations

import datetime as dt
import html as htmllib
import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import infra

log = logging.getLogger("jarvis.infra.update")

DEFAULTS = {"min_free_mb": 3000, "extra_free_mb_without_cache_dir": 2000, "min_boot_mb": 300,
            "min_cache_free_mb": 4000, "cache_dir": "/var/oled", "journal_max": "300M", "log_days": 14,
            "parallel": 4, "host_timeout_minutes": 90, "poll_seconds": 60}
FAILED = ("failed", "unfinished")

# Each script arrives on standard input, so every command in it reads from /dev/null.
# The lines in front of it set its variables (see header()).

# Cleanup and the facts the decision needs. MODE=plan only counts.
PREPARE = r'''
free() { df -Pm "$1" 2>/dev/null < /dev/null | awk 'NR==2{print $4}'; }
in_use() { sudo -n find /proc/[0-9]*/fd -lname "$1" 2>/dev/null < /dev/null | grep -q .; }
if ! sudo -n true 2>/dev/null < /dev/null; then echo "sudo=no"; echo "done=1"; exit 0; fi
echo "sudo=yes"
echo "host=$(hostname)"
echo "root_free_before=$(free /)"
echo "failed_units=$(systemctl --failed --no-legend --plain 2>/dev/null < /dev/null | awk '{print $1}' | tr '\n' ' ')"
busy=$( { pgrep -x dnf; pgrep -x yum; systemctl list-units 'pkg-update-*' --state=active --no-legend --plain; } 2>/dev/null < /dev/null | grep -c .)
echo "busy=$busy"
if [ "$busy" -gt 0 ]; then echo "done=1"; exit 0; fi
echo "journal_before=$(sudo -n journalctl --disk-usage 2>/dev/null < /dev/null | grep -o '[0-9.]*[KMGT]' | head -1)"
[ "$MODE" = apply ] && sudo -n journalctl --vacuum-size="$JOURNAL_MAX" > /dev/null 2>&1 < /dev/null
now=$(date +%s); removed=0; removed_mb=0; compressed=0
while IFS= read -r f; do
  in_use "$f" && continue
  age=$(( (now - $(sudo -n stat -c %Y "$f" < /dev/null)) / 86400 )); mb=$(( $(sudo -n stat -c %s "$f" < /dev/null) / 1048576 ))
  if [ "$age" -ge "$LOG_DAYS" ]; then
    removed=$((removed + 1)); removed_mb=$((removed_mb + mb)); [ "$MODE" = apply ] && sudo -n rm -f "$f" < /dev/null
  elif [ "$mb" -ge 1 ] && [ "$(free /)" -gt $((mb / 4 + 1000)) ]; then
    # gzip writes the compressed copy before it removes the original: only with room for it
    compressed=$((compressed + 1)); [ "$MODE" = apply ] && sudo -n gzip -f "$f" < /dev/null
  fi
done < <(sudo -n find /var/log -xdev -type f -name '*-20[0-9][0-9][0-9][0-9][0-9][0-9]' -not -path '/var/log/audit/*' 2>/dev/null < /dev/null)
echo "rotated_removed=$removed"; echo "rotated_removed_mb=$removed_mb"; echo "rotated_compressed=$compressed"
old() { sudo -n find /var/log -xdev -type f \( -name '*.gz' -o -name '*.xz' -o -name '*.bz2' -o -name 'pkg-update-*.log' \) -mtime +30 -not -path '/var/log/audit/*' "$@" 2>/dev/null < /dev/null; }
echo "old_removed=$(old -printf '%s\n' | awk '{n++; s+=$1} END{printf "%d", n}')"
echo "old_removed_mb=$(old -printf '%s\n' | awk '{s+=$1} END{printf "%d", s/1048576}')"
[ "$MODE" = apply ] && old -delete
tmp() { sudo -n du -sxm /tmp /var/tmp 2>/dev/null < /dev/null | awk '{s+=$1} END{print s+0}'; }
echo "tmp_before_mb=$(tmp)"
[ "$MODE" = apply ] && sudo -n systemd-tmpfiles --clean > /dev/null 2>&1 < /dev/null
echo "tmp_after_mb=$(tmp)"
cache_mb() { sudo -n du -sxm /var/cache/dnf 2>/dev/null < /dev/null | cut -f1; }
echo "pkg_cache_mb=$(cache_mb)"
# CLEAN=packages on a host with nothing to install: it keeps its repository data, so the check after the
# update need not fetch it all again (more than 5 minutes on a small VM). A host to update cleans all.
[ "$MODE" = apply ] && sudo -n dnf clean "$CLEAN" > /dev/null 2>&1 < /dev/null
echo "pkg_cache_left_mb=$(cache_mb)"
left=0
for d in "$CACHE_DIR"/pkg-update-cache-*; do
  [ -d "$d" ] || continue; mountpoint -q "$d" 2>/dev/null && continue
  left=$((left + 1)); [ "$MODE" = apply ] && sudo -n rm -rf "$d" < /dev/null
done
echo "leftovers_removed=$left"
echo "root_free_after=$(free /)"
echo "boot_free=$(free /boot)"
if [ -n "$CACHE_DIR" ] && mountpoint -q "$CACHE_DIR" 2>/dev/null < /dev/null; then echo "cache_free=$(free "$CACHE_DIR")"; fi
echo "kernel=$(uname -r)"
echo "done=1"
'''

# Runs as root inside the detached job; LOG, CACHE, MIN_FREE_MB and MIN_BOOT_MB are set above it.
JOB = r'''
exec > "$LOG" 2>&1 < /dev/null
rm -f "$0"
free() { df -Pm "$1" | awk 'NR==2{print $4}'; }
echo "== start $(date -u)"
echo "ROOT_FREE_START=$(free /)"
if [ -n "$CACHE" ]; then
  dnf clean all > /dev/null 2>&1
  if mkdir -p "$CACHE" && mount --bind "$CACHE" /var/cache/dnf; then
    trap 'umount /var/cache/dnf 2>/dev/null; rm -rf "$CACHE"' EXIT
    echo "package cache redirected to $CACHE"
  else
    echo "could not redirect the package cache"; echo DNF_EXIT=98; echo ALL_DONE; exit 0
  fi
fi
if [ "$(free /)" -lt "$MIN_FREE_MB" ]; then echo "only $(free /) MB free on /, $MIN_FREE_MB needed"; echo DNF_EXIT=99; echo ALL_DONE; exit 0; fi
if [ "$(free /boot)" -lt "$MIN_BOOT_MB" ]; then
  plan=$(dnf update --assumeno --setopt=skip_if_unavailable=True 2>&1)
  kernels() { printf '%s\n' "$plan" | awk -v h="$1" '$0 ~ "^" h ":" {s=1; next} /^[A-Za-z]/ {s=0} s && $1 ~ /^kernel(-uek)?(-core)?$/ {print $1}' | sort | uniq -c; }
  if [ "$(kernels Installing)" != "$(kernels Removing)" ]; then
    echo "only $(free /boot) MB free on /boot, and a new kernel would not replace an old one"; echo DNF_EXIT=97; echo ALL_DONE; exit 0
  fi
  echo "/boot has $(free /boot) MB free; every new kernel replaces an old one"
fi
if rpm -q linux-firmware > /dev/null 2>&1; then
  echo "== firmware first (the largest package)"
  dnf -y update --setopt=skip_if_unavailable=True 'linux-firmware*'; echo DNF_STEP0_EXIT=$?
  if [ "$(free /)" -lt "$MIN_FREE_MB" ]; then echo "only $(free /) MB free on / after the firmware"; echo DNF_EXIT=99; echo ALL_DONE; exit 0; fi
fi
echo "== dnf -y update"
dnf -y update --setopt=skip_if_unavailable=True; echo DNF_EXIT=$?
echo "== ksplice $(date -u)"
if command -v uptrack-upgrade > /dev/null 2>&1; then uptrack-upgrade -y; echo KSPLICE_EXIT=$?
elif command -v ksplice > /dev/null 2>&1; then ksplice -y kernel upgrade; echo KSPLICE_EXIT=$?; fi
if command -v ksplice > /dev/null 2>&1 && ksplice user show --available 2>/dev/null | grep -q '^Install \['; then
  ksplice -y user upgrade; echo KSPLICE_USER_EXIT=$?
fi
echo "ROOT_FREE_END=$(free /)"
echo "== end $(date -u)"
echo ALL_DONE
'''

# Writes the job to a file (no systemd specifier expansion of its text) and starts it detached.
LAUNCH = r'''
STAMP=$(date -u +%Y%m%dT%H%M%SZ); UNIT=pkg-update-$STAMP; LOG=/var/log/$UNIT.log; FILE=/var/tmp/$UNIT.sh
CACHE=""; [ -n "$CACHE_DIR" ] && CACHE=$CACHE_DIR/pkg-update-cache-$STAMP
printf 'LOG=%s\nCACHE=%s\nMIN_FREE_MB=%s\nMIN_BOOT_MB=%s\n' "$LOG" "$CACHE" "$MIN_FREE_MB" "$MIN_BOOT_MB" | sudo -n tee "$FILE" > /dev/null
sudo -n tee -a "$FILE" > /dev/null <<'END_OF_UPDATE_JOB'
{{JOB}}
END_OF_UPDATE_JOB
sudo -n chmod 700 "$FILE" < /dev/null
if sudo -n systemd-run --unit="$UNIT" --description="Package and Ksplice update, no reboot" --collect /bin/bash "$FILE" > /dev/null 2>&1 < /dev/null; then
  echo "unit=$UNIT"; echo "log=$LOG"
fi
echo "done=1"
'''.replace("{{JOB}}", JOB.strip("\n"))

POLL = r'''
sudo -n grep -E '^(DNF[A-Z0-9_]*|KSPLICE[A-Z_]*)_EXIT=|^ALL_DONE' "$LOG" < /dev/null | tr '\n' ' ' | sed 's/^/marks=/'; echo
echo "state=$(systemctl is-active "$UNIT" 2>/dev/null < /dev/null)"
echo "done=1"
'''

# Read-only, after the job.
AFTER = r'''
echo "marks=$(sudo -n grep -E '^(DNF[A-Z0-9_]*|KSPLICE[A-Z_]*)_EXIT=|^ALL_DONE' "$LOG" < /dev/null | tr '\n' ' ')"
echo "packages=$(sudo -n grep -c -E '^  (Upgrading|Installing|Reinstalling|Downgrading) +:' "$LOG" < /dev/null)"
echo "refused=$(sudo -n grep -E '^(only|could not) ' "$LOG" < /dev/null | head -1)"
sudo -n grep -E '^(Error|Failed|error:)|warning: .*(scriptlet|failed)|^Ignoring repositories' "$LOG" < /dev/null | grep -v -E 'Failed loading plugin|remove failed: No such file' | sort -u | head -4 | cut -c1-230 | sed 's/^/problem=/'
if command -v ksplice > /dev/null 2>&1; then
  av=$(sudo -n timeout 150 ksplice kernel show --available 2>&1 < /dev/null); echo "ks_avail_rc=$?"
  echo "ks_avail=$(printf '%s\n' "$av" | grep -c '^\[')"
  echo "ks_applied=$(sudo -n timeout 150 ksplice kernel show 2>/dev/null < /dev/null | grep -c '^\[')"
  echo "ks_effective=$(sudo -n timeout 60 ksplice kernel uname -r 2>/dev/null < /dev/null | tail -1)"
  echo "ks_user_avail=$(sudo -n timeout 150 ksplice user show --available 2>/dev/null < /dev/null | grep -c '^Install \[')"
  # the processes Ksplice could not patch (not the blacklisted ones listed after them)
  sudo -n awk '/unable to patch/ {f=1} /not patched due to blacklisting/ {f=0} f && /^ - / {print}' "$LOG" < /dev/null \
    | sort -u | head -3 | cut -c1-80 | sed 's/^ - /ks_unpatched=/'
elif command -v uptrack-show > /dev/null 2>&1; then
  av=$(sudo -n timeout 150 uptrack-show --available 2>&1 < /dev/null); echo "ks_avail_rc=$?"
  echo "ks_avail=$(printf '%s\n' "$av" | grep -c '^\[')"
  echo "ks_applied=$(sudo -n timeout 150 uptrack-show 2>/dev/null < /dev/null | grep -c '^\[')"
  echo "ks_effective=$(sudo -n uptrack-uname -r 2>/dev/null < /dev/null)"
fi
failed=$(systemctl --failed --no-legend --plain 2>/dev/null < /dev/null | awk '{print $1}' | tr '\n' ' ')
echo "failed_units=$failed"
# a unit that also failed in the day before the job (one that keeps failing on a timer) is not news
s=${LOG##*pkg-update-}; s=${s%.log}
start=$(date -u -d "${s:0:4}-${s:4:2}-${s:6:2} ${s:9:2}:${s:11:2}:${s:13:2}" +%s 2>/dev/null < /dev/null)
if [ -n "$start" ]; then
  for u in $failed; do
    sudo -n journalctl -u "$u" --since "@$((start - 86400))" --until "@$start" --no-pager -q < /dev/null 2>/dev/null | grep -q "Failed with result" && echo "failed_before=$u"
  done
fi
echo "kernel=$(uname -r)"
v=$(sudo -n grubby --default-kernel 2>/dev/null < /dev/null); v=${v#/boot/vmlinuz-}
echo "default_kernel=$v"
[ -n "$v" ] && echo "default_initramfs_mb=$(sudo -n stat -c %s "/boot/initramfs-$v.img" 2>/dev/null < /dev/null | awk '{print int($1/1048576)}')"
echo "root_free=$(df -Pm / < /dev/null | awk 'NR==2{print $4}')"
echo "boot_free=$(df -Pm /boot < /dev/null | awk 'NR==2{print $4}')"
if command -v needs-restarting > /dev/null 2>&1; then sudo -n needs-restarting -r > /dev/null 2>&1 < /dev/null; echo "reboot_rc=$?"; fi
echo "done=1"
'''

# Read-only: what holds the room on / (only asked when a host is skipped for lack of it).
SPACE = r'''
sudo -n timeout 90 du -xm --max-depth=3 / 2>/dev/null < /dev/null | sort -rn | sed -n '2,9p' | tr '\t' ' ' | sed 's/^/space=/'
echo "done=1"
'''


def header(**values) -> str:
    """Shell assignments for the front of a script; values are numbers, sizes or paths."""
    for v in values.values():
        if not re.fullmatch(r"[A-Za-z0-9_./:+-]*", str(v)):
            raise ValueError("unsafe value for a remote script: %r" % v)
    return "".join("%s=%s\n" % (k, v) for k, v in values.items())


def answer(text: str) -> Dict[str, object]:
    """key=value lines; `problem` and `space` may repeat. Refuses an answer without done=1."""
    kv: Dict[str, object] = {}
    for line in (text or "").splitlines():
        key, sep, value = line.partition("=")
        if not sep or not key.replace("_", "").isalnum():
            continue
        if key in ("problem", "space", "failed_before", "ks_unpatched"):
            kv.setdefault(key, []).append(value.strip())       # type: ignore[union-attr]
        else:
            kv[key] = value.strip()
    if kv.get("done") != "1":
        raise ValueError("incomplete answer")
    return kv


def number(kv: dict, key: str) -> Optional[int]:
    v = str(kv.get(key, ""))
    return int(v) if v.isdigit() else None


def marks(text: str) -> Dict[str, int]:
    """'DNF_EXIT=0 KSPLICE_EXIT=0 ALL_DONE' -> {'DNF_EXIT': 0, 'KSPLICE_EXIT': 0, 'ALL_DONE': 1}."""
    out: Dict[str, int] = {}
    for word in (text or "").split():
        key, sep, value = word.partition("=")
        if sep and value.lstrip("-").isdigit():
            out[key] = int(value)
        elif word == "ALL_DONE":
            out["ALL_DONE"] = 1
    return out


def size_bytes(text: str) -> Optional[float]:
    """'1.2G' or '300M' (journalctl's sizes) in bytes."""
    m = re.fullmatch(r"([0-9.]+)([KMGT]?)B?", str(text or "").strip())
    if not m:
        return None
    return float(m.group(1)) * 1024 ** "_KMGT".index(m.group(2) or "_")


def major(os_name: str) -> str:
    m = re.search(r"(\d+)(?:\.\d+)?\s*$", os_name or "")
    return m.group(1) if m else "?"


def family(kernel: str) -> str:
    return "uek" if "uek" in (kernel or "") else "rhck"


def wants_job(h: dict) -> bool:
    """Something to install, or the check could not tell."""
    ks = h.get("ksplice") or {}
    if h.get("updates") is None or h.get("updates"):
        return True
    if ks.get("installed") and (ks.get("pending") is None or ks.get("pending") or ks.get("user_pending")):
        return True
    return False


class Updater:
    def __init__(self, servers: "infra.Infrastructure", sleep: Callable[[float], None] = time.sleep,
                 directory=None):
        self.servers = servers
        given = (servers.cfg.get("update") or {})
        self.enabled = bool(given.get("enabled"))
        self.cfg = dict(DEFAULTS, **given)
        self.sleep = sleep
        self.path = (Path(directory) if directory else infra.DIR) / "infra-update.json"
        self.results: List[dict] = []
        self.started: Optional[float] = None
        self.finished: Optional[float] = None
        self.dry_run = False

    # --- one host --------------------------------------------------------------------------
    def ssh(self, h: dict, script: str, timeout: float) -> Tuple[int, str, str]:
        scfg = self.servers.cfg.get("ssh") or {}
        given = next((x.get("user") for x in self.servers.cfg.get("hosts") or []
                      if (x.get("name") or x.get("host")) == h["name"]), None)
        cmd = infra.ssh_command(h["address"], given or scfg.get("user"), scfg.get("identity"), scfg.get("options"))
        return self.servers.run_cmd(cmd, script, timeout)

    def ask(self, h: dict, script: str, timeout: float = 600) -> Dict[str, object]:
        rc, out, err = self.ssh(h, script, timeout)
        try:
            return answer(out)
        except ValueError:
            raise RuntimeError(infra.last_line(err) or "no usable answer (exit %d)" % rc)

    def update_host(self, h: dict) -> dict:
        r: dict = {"name": h["name"], "group": h.get("group", ""), "os": h.get("os", ""), "outcome": "",
                   "reason": "", "warnings": [], "cleanup": {}, "after": {}}
        try:
            return self._update_host(h, r)
        except Exception as e:                       # includes an SSH timeout
            log.warning("server update %s: %s", h["name"], e)
            r.update(outcome="unreachable" if not r["cleanup"] else "failed", reason=str(e)[:200])
            return r

    def _update_host(self, h: dict, r: dict) -> dict:
        c = self.cfg
        cache_dir = str(c.get("cache_dir") or "")
        job = wants_job(h)
        prep = self.ask(h, header(MODE="plan" if self.dry_run else "apply", JOURNAL_MAX=c["journal_max"],
                                  LOG_DAYS=int(c["log_days"]), CACHE_DIR=cache_dir,
                                  CLEAN="all" if job else "packages") + PREPARE, 900)
        if prep.get("sudo") != "yes":
            return dict(r, outcome="skipped", reason="no passwordless sudo")
        if number(prep, "busy"):
            return dict(r, outcome="skipped", reason="the package manager is busy (another update is running)")
        r["cleanup"] = {k: prep.get(k) for k in ("root_free_before", "root_free_after", "journal_before",
                                                  "rotated_removed", "rotated_removed_mb", "rotated_compressed",
                                                  "old_removed", "old_removed_mb", "tmp_before_mb", "tmp_after_mb",
                                                  "pkg_cache_mb", "pkg_cache_left_mb", "leftovers_removed", "boot_free")}
        before_failed = set(str(prep.get("failed_units", "")).split())
        if not job:
            return dict(r, outcome="current", reason="nothing waiting")
        cache_free = number(prep, "cache_free")
        use_cache = bool(cache_dir) and cache_free is not None and cache_free >= int(c["min_cache_free_mb"])
        need = int(c["min_free_mb"]) + (0 if use_cache else int(c["extra_free_mb_without_cache_dir"]))
        root = number(prep, "root_free_after") or 0
        if self.dry_run:
            # nothing was removed in a plan: count what the cleanup would have freed
            root += (number(prep, "pkg_cache_mb") or 0) + (number(prep, "rotated_removed_mb") or 0)
        if root < need:
            r.update(outcome="skipped", reason="only %d MB free on / after cleanup; %d MB needed%s"
                     % (root, need, "" if use_cache else " (no separate volume for the package cache)"))
            try:
                r["space"] = self.ask(h, SPACE, 180).get("space") or []
            except Exception:
                pass
            return r
        if self.dry_run:
            return dict(r, outcome="plan", reason="would update (%d MB free on /, cache %s)"
                        % (root, cache_dir if use_cache else "on /"))
        start = self.ask(h, header(CACHE_DIR=cache_dir if use_cache else "", MIN_FREE_MB=need,
                                   MIN_BOOT_MB=int(c["min_boot_mb"])) + LAUNCH, 300)
        if not start.get("unit"):
            return dict(r, outcome="failed", reason="the update job did not start")
        unit, logf = str(start["unit"]), str(start["log"])
        r["log"] = logf
        log.info("server update %s: %s started", h["name"], unit)
        deadline = time.monotonic() + float(c["host_timeout_minutes"]) * 60
        finished = False
        while time.monotonic() < deadline:
            self.sleep(float(c["poll_seconds"]))
            try:
                p = self.ask(h, header(LOG=logf, UNIT=unit) + POLL, 120)
            except Exception:                           # SSH drops while OpenSSH is replaced: keep waiting
                continue
            if marks(str(p.get("marks", ""))).get("ALL_DONE") or p.get("state") not in ("active", "activating", "reloading"):
                finished = True
                break
        after = self.ask(h, header(LOG=logf) + AFTER, 900)
        r["after"] = after
        m = marks(str(after.get("marks", "")))
        r["packages"] = number(after, "packages") or 0
        if not finished:
            r.update(outcome="unfinished", reason="still running after %d minutes; left to finish on its own"
                     % int(c["host_timeout_minutes"]))
        elif "DNF_EXIT" not in m:
            r.update(outcome="failed", reason="the job ended without finishing (see %s)" % logf)
        elif m["DNF_EXIT"] in (97, 98, 99):
            r.update(outcome="skipped", reason=str(after.get("refused") or "refused by the job's own check"))
        elif m["DNF_EXIT"] != 0:
            r.update(outcome="failed", reason="dnf ended with exit %d" % m["DNF_EXIT"])
        elif r["packages"]:
            r.update(outcome="updated", reason="%d packages" % r["packages"])
        else:                                           # no packages: did Ksplice patch anything?
            ks = h.get("ksplice") or {}
            did = [what for key, n, what in (("KSPLICE_EXIT", ks.get("pending"), "kernel"),
                                             ("KSPLICE_USER_EXIT", ks.get("user_pending"), "user-space"))
                   if n and m.get(key) == 0]
            if did:
                r.update(outcome="updated", reason="Ksplice %s patches" % " and ".join(did))
            else:
                r.update(outcome="current", reason="nothing to install")
        for key, what in (("KSPLICE_EXIT", "Ksplice kernel"), ("KSPLICE_USER_EXIT", "Ksplice user-space")):
            if m.get(key):
                stuck = after.get("ks_unpatched") if key == "KSPLICE_USER_EXIT" else None
                r["warnings"].append("%s update ended with exit %d%s" % (what, m[key], " (could not patch: %s)"
                                     % ", ".join(stuck) if stuck else ""))    # type: ignore[arg-type]
        r["warnings"] += ["log: " + p for p in after.get("problem") or []]        # type: ignore[operator]
        new_failed = sorted(set(str(after.get("failed_units", "")).split()) - before_failed
                            - set(after.get("failed_before") or []))           # type: ignore[arg-type]
        if new_failed:
            r["warnings"].append("failed since the update: " + ", ".join(new_failed))
        running, default = str(after.get("kernel", "")), str(after.get("default_kernel", ""))
        if default and family(default) != family(running):
            r["warnings"].append("the next boot would start %s, not a kernel like the running %s" % (default, running))
        if default and (number(after, "default_initramfs_mb") or 0) < 1:
            r["warnings"].append("the default boot entry %s has no initramfs" % default)
        return r

    # --- all hosts ---------------------------------------------------------------------------
    def run(self, dry_run: bool = False, only: Optional[List[str]] = None, recheck: bool = True) -> List[dict]:
        """Update every host the last check reached: others first, then production in order."""
        self.dry_run, self.started, self.results = dry_run, self.servers.clock(), []
        skip = set(self.cfg.get("skip") or [])
        order = list(self.cfg.get("production") or [])
        hosts = [h for h in self.servers.hosts if (not only or h["name"] in only)]
        results: List[dict] = []
        for h in hosts:
            if h.get("state") != "ok":
                results.append({"name": h["name"], "group": h.get("group", ""), "os": h.get("os", ""),
                                "outcome": "not reached", "warnings": [],
                                "reason": h.get("reason") or "the check could not reach it"})
        reach = [h for h in hosts if h.get("state") == "ok"]
        for h in reach:
            if h["name"] in skip:
                results.append({"name": h["name"], "group": h.get("group", ""), "os": h.get("os", ""),
                                "outcome": "skipped", "reason": "listed under update.skip", "warnings": []})
        reach = [h for h in reach if h["name"] not in skip]
        first = [h for h in reach if h["name"] not in order]
        later = sorted((h for h in reach if h["name"] in order), key=lambda h: order.index(h["name"]))
        with ThreadPoolExecutor(max_workers=max(1, int(self.cfg["parallel"]))) as pool:
            done = list(pool.map(self.update_host, first))
        broken: Dict[str, List[str]] = {}
        for h, r in zip(first, done):
            if r["outcome"] in FAILED:
                broken.setdefault(major(h.get("os", "")), []).append(h["name"])
        for h in later:
            why = broken.get(major(h.get("os", "")))
            if why:
                done.append({"name": h["name"], "group": h.get("group", ""), "os": h.get("os", ""), "outcome": "held",
                             "warnings": [], "reason": "held: the update failed on %s (same Oracle Linux %s)"
                             % (", ".join(why), major(h.get("os", "")))})
                continue
            r = self.update_host(h)
            done.append(r)
            if r["outcome"] in FAILED:
                broken.setdefault(major(h.get("os", "")), []).append(h["name"])
        self.results = done + results
        if recheck and not dry_run:
            self.servers.check_all()                    # what is still waiting; also refreshes the display
        self.finished = self.servers.clock()
        self._save()
        log.info("server update: %s", self.report()[0])
        return self.results

    def run_and_mail(self) -> None:
        self.run()
        self.mail()

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"started": self.started, "finished": self.finished,
                                             "dry_run": self.dry_run, "results": self.results}, indent=1))
        except OSError as e:
            log.warning("server update result not saved: %s", e)

    # --- the second mail ---------------------------------------------------------------------
    def rows(self) -> List[Tuple[dict, str, List[str]]]:
        """(result, level, lines): worst first. Lines say what was done and what is still waiting."""
        now = {h["name"]: h for h in self.servers.hosts}
        out = []
        for r in self.results:
            lines: List[str] = []
            o = r["outcome"]
            lines.append({"updated": "updated: %s" % r.get("reason"), "current": "nothing to install",
                          "plan": r.get("reason") or "", "held": r.get("reason") or "held"}.get(o) or
                         "%s: %s" % (o, r.get("reason") or ""))
            cl = r.get("cleanup") or {}
            if cl.get("root_free_before") and cl.get("root_free_after"):
                gained = int(cl["root_free_after"]) - int(cl["root_free_before"])
                bits = []
                was, keep = size_bytes(cl.get("journal_before")), size_bytes(self.cfg["journal_max"])
                if was and keep and was > keep:
                    bits.append("journal %s -> %s" % (cl["journal_before"], self.cfg["journal_max"]))
                if int(cl.get("rotated_removed") or 0) + int(cl.get("old_removed") or 0):
                    bits.append("%d old logs removed" % (int(cl.get("rotated_removed") or 0) + int(cl.get("old_removed") or 0)))
                if int(cl.get("rotated_compressed") or 0):
                    bits.append("%s compressed" % cl["rotated_compressed"])
                if cl.get("tmp_before_mb") and cl.get("tmp_after_mb") and int(cl["tmp_before_mb"]) > int(cl["tmp_after_mb"]):
                    bits.append("tmp %s -> %s MB" % (cl["tmp_before_mb"], cl["tmp_after_mb"]))
                cache = int(cl.get("pkg_cache_mb") or 0)
                if not self.dry_run and cl.get("pkg_cache_left_mb") is not None:
                    cache -= int(cl["pkg_cache_left_mb"] or 0)              # what the clean removed
                if cache > 0:
                    bits.append("package cache %d MB" % cache)
                lines.append("cleanup%s: %s; %d MB %s on /, %s MB free" % (" (plan)" if self.dry_run else "",
                             ", ".join(bits) or "nothing to remove", abs(gained),
                             "freed" if gained >= 0 else "used", cl["root_free_after"]))
            for s in r.get("space") or []:
                lines.append("on /: " + s.replace(" ", " MB ", 1))
            a = r.get("after") or {}
            if a.get("ks_effective"):
                lines.append("Ksplice: %s kernel updates waiting, effective kernel %s"
                             % (a.get("ks_avail") if a.get("ks_avail_rc") == "0" else "?", a["ks_effective"]))
            h = now.get(r["name"]) or {}
            if not self.dry_run and h.get("state") == "ok" and o not in ("not reached",):
                ks = h.get("ksplice") or {}
                waiting = "unknown" if h.get("updates") is None else "%d updates (%s security)" % (h["updates"], h.get("security"))
                kw = "" if not ks.get("installed") else ", Ksplice %s" % (
                    "?" if ks.get("pending") is None else ks["pending"] + (ks.get("user_pending") or 0))
                lines.append("now waiting: %s%s" % (waiting, kw))
            lines += r.get("warnings") or []
            if h.get("reboot"):
                lines.append("a reboot is recommended (not done: no reboots)")
            level = ("crit" if o in FAILED else "warn" if o in ("skipped", "held") or r.get("warnings")
                     else "skip" if o == "not reached" else "ok")
            out.append((r, level, lines))
        return sorted(out, key=lambda x: (infra.ORDER[x[1]], x[0]["name"].lower()))

    def report(self) -> Tuple[str, str, str]:
        rows = self.rows()
        count = lambda *names: sum(1 for r, level, lines in rows if r["outcome"] in names)
        parts = []
        for names, word in ((("updated",), "updated"), (("current",), "current"), (("plan",), "to update"),
                            (FAILED, "failed"), (("held",), "held"), (("skipped",), "skipped"),
                            (("not reached", "unreachable"), "not reached")):
            if count(*names):
                parts.append("%d %s" % (count(*names), word))
        subject = ("Server update plan: " if self.dry_run else "Server updates: ") + (", ".join(parts) or "no hosts")
        when = dt.datetime.fromtimestamp(self.started).strftime("%A %-d %B %Y, %-I:%M %p") if self.started else "never"
        took = (self.finished - self.started) if self.started and self.finished else None
        head = "Server %s, %s%s" % ("update plan (nothing changed)" if self.dry_run else "updates", when,
                                    " (took %d min)" % max(1, round(took / 60)) if took else "")
        text = [head, "No server was rebooted.", ""]
        for r, level, lines in rows:
            what = " %s" % r["os"].replace("Oracle Linux Server", "OL") if r.get("os") else ""
            text.append("%s%s" % (r["name"], what))
            text += ["    " + l for l in lines]
            text.append("")
        return subject, "\n".join(text), self.page(subject, head, rows)

    def page(self, subject: str, head: str, rows) -> str:
        esc = htmllib.escape
        worst = rows[0][1] if rows else "ok"
        accent = infra.TONE["crit" if worst == "crit" else "warn" if worst == "warn" else "ok"]
        out = ['<!DOCTYPE html>', '<html lang="en"><head><meta charset="utf-8">',
               '<meta name="viewport" content="width=device-width, initial-scale=1">',
               '<meta name="color-scheme" content="light dark"><title>%s</title>' % esc(subject),
               '<style>@media (prefers-color-scheme: dark) { .bg { background:#0d1217 !important } '
               '.card { background:#161d25 !important; border-color:#27323d !important } .ink { color:#e8eef4 !important } '
               '.mute { color:#93a4b5 !important } .rule { border-color:#27323d !important } }</style>',
               '</head><body class="bg" style="margin:0;padding:0;background:#eef1f5">',
               '<table role="presentation" width="100%%" cellspacing="0" cellpadding="0" class="bg" '
               'style="background:#eef1f5;font-family:%s"><tr><td align="center" style="padding:28px 12px">' % infra.FONT,
               '<table role="presentation" width="680" cellspacing="0" cellpadding="0" class="card" style="width:100%%;'
               'max-width:680px;background:#ffffff;border:1px solid %s;border-top:4px solid %s;border-radius:12px">'
               % (infra.RULE, accent),
               '<tr><td style="padding:28px 34px 10px">',
               '<div class="mute" style="font-size:13px;color:%s">%s · server updates</div>'
               % (infra.MUTED, esc(self.servers.all.get("assistant_name", "Hearth"))),
               '<div class="ink" style="font-size:23px;line-height:29px;font-weight:650;color:%s;margin-top:6px">%s</div>'
               % (infra.INK, esc(subject.split(": ", 1)[-1])),
               '<div class="mute" style="font-size:14px;line-height:20px;color:%s;margin-top:6px">%s · no server was rebooted</div>'
               % (infra.MUTED, esc(head)), '</td></tr>']
        for r, level, lines in rows:
            what = (r.get("os") or "").replace("Oracle Linux Server", "OL")
            first, rest = (lines[0] if lines else ""), lines[1:]
            out.append('<tr><td style="padding:0 34px"><div class="rule" style="border-top:1px solid %s;padding:11px 0">'
                       '<div class="ink" style="font-size:15px;font-weight:600;color:%s"><span style="color:%s">&#9679;</span>'
                       '&nbsp; %s <span class="mute" style="font-weight:400;font-size:12px;color:%s">%s</span></div>'
                       '<div style="font-size:13px;line-height:19px;color:%s">%s</div>%s</div></td></tr>'
                       % (infra.RULE, infra.INK, infra.TONE[level], esc(r["name"]), infra.MUTED, esc(what),
                          infra.TONE[level] if level != "ok" else infra.INK, esc(first),
                          "".join('<div class="mute" style="font-size:12px;line-height:18px;color:%s">%s</div>'
                                  % (infra.MUTED, esc(l)) for l in rest)))
        out += ['<tr><td class="mute" style="padding:18px 34px 28px;font-size:12px;line-height:18px;color:%s">' % infra.MUTED,
                'Cleanup removes only old rotated logs, compressed logs, the package cache and what the system\'s own tmp '
                'rules allow; the journal keeps its newest %s. Updates run as a detached job on each host; the cache sits '
                'on a separate volume when there is one. Hosts are never rebooted.' % esc(str(self.cfg["journal_max"])),
                '</td></tr></table></td></tr></table></body></html>']
        return "\n".join(out)

    def mail(self) -> bool:
        to = self.servers.recipients()
        if not to:
            log.warning("server update report not mailed: set infrastructure.email.to (or email_reports.to)")
            return False
        subject, text, html = self.report()
        self.servers.send(subject, text, html, to)
        log.info("server update report mailed to %d address(es): %s", len(to), subject)
        return True

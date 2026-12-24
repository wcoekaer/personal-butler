"""Servers: a daily patch check over SSH (infrastructure).

For every host: package updates waiting (dnf/yum) and how many of them are security
updates, Ksplice (is it set up, are live kernel updates waiting), how full the root
disk is, uptime, and whether a reboot is recommended. The result is mailed each
morning and shown in the display's Network and Infrastructure panel.

Hosts come from a list in the config and, optionally, from the OCI command line
tool: every running instance of the listed profiles, in every region the tenancy
subscribes to, reached at its public address.

The check only asks questions. The script in REMOTE is all that runs on a host; it
needs a login that works without a prompt (an SSH key) and passwordless sudo.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import html as htmllib
import json
import logging
import os
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

log = logging.getLogger("jarvis.infra")

DIR = Path(os.path.expanduser("~/Library/Caches/jarvis"))
RETRY_S = 2 * 3600          # after a run that did not finish
STALE_S = 36 * 3600         # the display marks an older result
ORDER = {"crit": 0, "warn": 1, "ok": 2, "skip": 3}

# Printed as key=value lines; every command reads from /dev/null so none can swallow
# the rest of this script, which arrives on standard input. MIN_FREE_MB is set in front
# of it (infrastructure.min_free_mb).
REMOTE = r'''
. /etc/os-release 2>/dev/null
echo "os=$PRETTY_NAME"
echo "arch=$(uname -m)"
echo "host=$(hostname)"
echo "kernel=$(uname -r)"
echo "uptime_days=$(awk '{print int($1/86400)}' /proc/uptime)"
df -Pm / | awk 'NR==2 {sub("%","",$5); print "disk_percent=" $5; print "disk_free_mb=" $4}'
if ! sudo -n true 2>/dev/null < /dev/null; then echo "sudo=no"; echo "done=1"; exit 0; fi
echo "sudo=yes"
PM=$(command -v dnf || command -v yum)
free_mb=$(df -Pm / | awk 'NR==2 {print $4}')
if [ -z "$PM" ]; then
  echo "updates_rc=1"; echo "updates_err=no dnf or yum on this host"
elif [ "$free_mb" -lt "$MIN_FREE_MB" ]; then
  # the query refreshes repository data on the root disk (it can be more than a gigabyte): not on a disk this full
  echo "updates_rc=1"; echo "security_rc=1"; echo "updates_skip=$free_mb"
else
  count() { awk '/^Obsoleting Packages/{exit} NF==3 && $1 ~ /\.(aarch64|x86_64|noarch|i686)$/ {n++} END{print n+0}'; }
  out=$(sudo -n timeout 300 $PM -q check-update 2>&1 < /dev/null); rc=$?
  echo "updates_rc=$rc"; echo "updates=$(printf '%s\n' "$out" | count)"
  echo "updates_obsoletes=$(printf '%s\n' "$out" | grep -c '^Obsoleting Packages')"
  if [ $rc -ne 0 ] && [ $rc -ne 100 ]; then
    echo "updates_err=$(printf '%s\n' "$out" | grep -v 'Failed loading plugin' | tail -1 | cut -c1-200)"
  fi
  out=$(sudo -n timeout 300 $PM -q check-update --security 2>&1 < /dev/null); rc=$?
  echo "security_rc=$rc"; echo "security=$(printf '%s\n' "$out" | count)"
  echo "security_obsoletes=$(printf '%s\n' "$out" | grep -c '^Obsoleting Packages')"
fi
if command -v needs-restarting >/dev/null 2>&1; then
  sudo -n needs-restarting -r >/dev/null 2>&1 < /dev/null; echo "reboot_rc=$?"
fi
if command -v ksplice >/dev/null 2>&1; then KS=ksplice
elif command -v uptrack-show >/dev/null 2>&1; then KS=uptrack
else KS=none; fi
echo "ks_client=$KS"
if [ $KS != none ]; then
  if [ -f /etc/uptrack/uptrack.conf ]; then
    echo "ks_key=$(sudo -n awk -F= '/^accesskey/{gsub(/ /,"",$2); print ($2!="")?"set":"empty"}' /etc/uptrack/uptrack.conf < /dev/null)"
    echo "ks_autoinstall=$(sudo -n awk -F= '/^autoinstall/{gsub(/ /,"",$2); print $2}' /etc/uptrack/uptrack.conf < /dev/null)"
  fi
  if [ $KS = ksplice ]; then
    av=$(sudo -n timeout 150 ksplice kernel show --available 2>&1 < /dev/null); echo "ks_avail_rc=$?"
    echo "ks_installed=$(sudo -n timeout 150 ksplice kernel show 2>/dev/null < /dev/null | grep -c '^\[')"
    echo "ks_effective=$(sudo -n timeout 60 ksplice kernel uname -r 2>/dev/null < /dev/null | tail -1)"
    echo "ks_user_avail=$(sudo -n timeout 150 ksplice user show --available 2>/dev/null < /dev/null | grep -c '^Install \[')"
  else
    av=$(sudo -n timeout 150 uptrack-show --available 2>&1 < /dev/null); echo "ks_avail_rc=$?"
    echo "ks_installed=$(sudo -n timeout 150 uptrack-show 2>/dev/null < /dev/null | grep -c '^\[')"
    echo "ks_effective=$(sudo -n uptrack-uname -r 2>/dev/null < /dev/null)"
  fi
  echo "ks_avail=$(printf '%s\n' "$av" | grep -c '^\[')"
  echo "ks_avail_msg=$(printf '%s\n' "$av" | grep -v '^\[' | grep -v '^$' | head -2 | tr '\n' '|' | cut -c1-200)"
fi
echo "done=1"
'''


def run_command(cmd: List[str], input: Optional[str] = None, timeout: Optional[float] = None) -> Tuple[int, str, str]:
    p = subprocess.run(cmd, input=input, capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout, p.stderr


def find_cli() -> str:
    found = shutil.which("oci")
    return found or next((p for p in ("/opt/homebrew/bin/oci", "/usr/local/bin/oci") if os.path.exists(p)), "oci")


def last_line(text: str) -> str:
    """The last line that says something (ssh adds notices that are not the reason)."""
    lines = [l.strip() for l in (text or "").splitlines()
             if l.strip() and not l.startswith("**") and "Permanently added" not in l]
    return lines[-1][:200] if lines else ""


# --------------------------------------------------------------------------- one host
def parse(text: str) -> dict:
    """The script's key=value answer as a result. A count is None when the host
    could not say (a failed query is never read as "nothing waiting")."""
    kv: Dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and key.replace("_", "").isalnum():
            kv[key] = value.strip()
    if kv.get("done") != "1":
        raise ValueError("incomplete answer")

    def num(key: str) -> Optional[int]:
        v = kv.get(key, "")
        return int(v) if v.isdigit() else None

    def waiting(count_key: str, rc_key: str) -> Optional[int]:
        rc, n = kv.get(rc_key), num(count_key)
        if rc == "0":
            return 0
        if rc == "100" and not n and kv.get(count_key + "_obsoletes", "0") != "0":
            return 0        # exit 100 for an "Obsoleting Packages" listing alone: an update would install nothing
        return n if rc == "100" and n else None        # 100 with no package lines: not understood

    r: dict = {"os": kv.get("os", ""), "arch": kv.get("arch", ""), "hostname": kv.get("host", ""),
               "kernel": kv.get("kernel", ""), "uptime_days": num("uptime_days")}
    if num("disk_percent") is not None:
        r["disk"] = {"percent": num("disk_percent"), "free_mb": num("disk_free_mb")}
    if kv.get("sudo") != "yes":
        r.update(updates=None, security=None, updates_error="no passwordless sudo on this host", ksplice=None, reboot=None)
        return r
    r["updates"], r["security"] = waiting("updates", "updates_rc"), waiting("security", "security_rc")
    if r["updates"] is None:
        r["updates_error"] = (("not run: only %s MB free on the root disk" % kv["updates_skip"]) if kv.get("updates_skip")
                              else kv.get("updates_err") or "the package query failed")
    r["reboot"] = {"1": True, "0": False}.get(kv.get("reboot_rc", ""))
    if kv.get("ks_client", "none") == "none":
        r["ksplice"] = {"installed": False}
    else:
        r["ksplice"] = {"installed": True, "configured": kv.get("ks_key") == "set",
                        "autoinstall": kv.get("ks_autoinstall") == "yes",
                        "pending": num("ks_avail") if kv.get("ks_avail_rc") == "0" else None,
                        "applied": num("ks_installed"), "user_pending": num("ks_user_avail") or 0,
                        "effective": kv.get("ks_effective", "")}
    return r


def assess(h: dict, cfg: dict) -> Tuple[str, str, List[str]]:
    """(level, short value for the display, notes for the mail).
    level: crit, warn, ok, or skip for a host that is not part of the picture."""
    if h.get("state") == "skipped":
        return "skip", "", [h.get("reason") or "not checked"]
    if h.get("state") == "unreachable":
        # a host that never answered is not an outage: it was never reachable from here
        return ("crit", "down", [h.get("reason") or "no answer"]) if h.get("last_ok") else ("skip", "", [h.get("reason") or "no answer"])
    notes: List[str] = []
    found: List[Tuple[str, str]] = []                   # (level, value), most important first
    disk = h.get("disk") or {}
    pct = disk.get("percent")
    if pct is not None and pct >= float(cfg.get("disk_crit_percent", 97)):
        found.append(("crit", "disk %d%%" % pct))
    if pct is not None and pct >= float(cfg.get("disk_warn_percent", 90)):
        notes.append("disk %d%% full, %s MB free" % (pct, disk.get("free_mb")))
    if h.get("updates") is None:
        found.append(("warn", "?"))
        why = h.get("updates_error") or "unknown"
        notes.append(("package check %s" % why) if why.startswith("not run") else "package check failed: %s" % why[:110])
    else:
        sec = h.get("security")
        if sec is None:
            found.append(("warn", "?"))
            notes.append("%d updates, security count unknown" % h["updates"])
        elif h["updates"]:
            notes.append("%d updates, %d security" % (h["updates"], sec))
        else:
            notes.append("no updates waiting")
        if sec:
            found.append(("warn", str(sec)))
    ks = h.get("ksplice")
    if ks and ks.get("installed"):
        if ks.get("pending") is None:
            found.append(("warn", "k?"))
            notes.append("Ksplice: update list not available")
        else:
            total = ks["pending"] + (ks.get("user_pending") or 0)
            if total:
                found.append(("warn", "k%d" % total))
                notes.append("Ksplice: %d waiting (%s applied)" % (total, ks.get("applied") or 0))
            else:
                notes.append("Ksplice current (%s applied)" % (ks.get("applied") or 0))
        if not ks.get("configured"):
            notes.append("Ksplice has no access key")
    elif ks is not None:
        notes.append("no Ksplice")
    if pct is not None and float(cfg.get("disk_warn_percent", 90)) <= pct < float(cfg.get("disk_crit_percent", 97)):
        found.append(("warn", "disk %d%%" % pct))
    if h.get("reboot"):
        notes.append("reboot recommended")
    if h.get("uptime_days") is not None:
        notes.append("up %d days" % h["uptime_days"])
    level, value = found[0] if found else ("ok", "ok")
    return level, value, notes


def ssh_command(address: str, user: Optional[str], identity: Optional[str], extra: Optional[List[str]] = None) -> List[str]:
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=30",
           "-o", "StrictHostKeyChecking=accept-new"]          # a new host is trusted once; a changed key is refused
    if identity:
        cmd += ["-o", "IdentitiesOnly=yes", "-i", str(Path(identity).expanduser())]
    cmd += list(extra or [])
    return cmd + [("%s@%s" % (user, address)) if user else address, "bash -s"]


# --------------------------------------------------------------------------- cloud
def discover(profiles: List[str], cli: str, run: Callable = run_command, problems: Optional[List[str]] = None) -> List[dict]:
    """Every running instance of each OCI profile, in every subscribed region:
    {name, group, address, profile}. address is None for an instance without a public one."""
    problems = problems if problems is not None else []

    def oci(profile: str, *args: str):
        rc, out, err = run([cli, "--profile", profile] + list(args) + ["--output", "json"], None, 120)
        if rc != 0:
            raise RuntimeError(last_line(err) or "exit %d" % rc)
        return json.loads(out)["data"] if out.strip() else []

    found: List[dict] = []
    for profile in profiles:
        try:
            regions = sorted(r["region-name"] for r in oci(profile, "iam", "region-subscription", "list"))
            names = {c["id"]: c["name"] for c in oci(profile, "iam", "compartment", "list", "--include-root",
                                                    "--compartment-id-in-subtree", "true", "--all")}
        except Exception as e:
            problems.append("%s: %s" % (profile, e))
            continue

        def region_hosts(region: str, profile=profile, names=names) -> List[dict]:
            try:
                items = (oci(profile, "--region", region, "search", "resource", "structured-search",
                             "--query-text", "query instance resources", "--limit", "1000") or {}).get("items") or []
            except Exception as e:
                problems.append("%s %s: %s" % (profile, region, e))
                return []
            out = []
            for i in items:
                if str(i.get("lifecycle-state", "")).upper() != "RUNNING":
                    continue
                address = None
                try:
                    vnics = oci(profile, "--region", region, "compute", "instance", "list-vnics", "--instance-id", i["identifier"])
                    address = next((v["public-ip"] for v in vnics if v.get("public-ip")), None)
                except Exception as e:
                    problems.append("%s %s %s: %s" % (profile, region, i.get("display-name"), e))
                out.append({"name": i["display-name"], "address": address, "profile": profile,
                            "group": " · ".join([profile, names.get(i.get("compartment-id"), "?"), region])})
            return out

        with ThreadPoolExecutor(max_workers=8) as pool:
            for hosts in pool.map(region_hosts, regions):
                found += hosts
    return sorted(found, key=lambda h: (h["name"].lower(), h["group"]))


# --------------------------------------------------------------------------- mail
def smtp_send(subject: str, text: str, html: str, to: List[str]) -> None:
    """Server settings come from .env, the same ones the briefing mail uses: SMTP_HOST,
    SMTP_PORT (587), SMTP_USERNAME, SMTP_PASSWORD, SMTP_FROM; SMTP_SSL=1 for port 465."""
    import smtplib
    from email.message import EmailMessage

    host = os.environ.get("SMTP_HOST")
    if not host:
        raise RuntimeError("SMTP_HOST not set in .env")
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = os.environ.get("SMTP_FROM") or os.environ.get("SMTP_USERNAME", "")
    msg["To"] = ", ".join(to)
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")
    port = int(os.environ.get("SMTP_PORT", "587"))
    if os.environ.get("SMTP_SSL") == "1" or port == 465:
        server = smtplib.SMTP_SSL(host, port, timeout=60)
    else:
        server = smtplib.SMTP(host, port, timeout=60)
        server.starttls()
    with server:
        if os.environ.get("SMTP_USERNAME"):
            server.login(os.environ["SMTP_USERNAME"], os.environ.get("SMTP_PASSWORD", ""))
        server.send_message(msg)


# --------------------------------------------------------------------------- the mail, as a page
INK, MUTED, RULE = "#16212c", "#66778a", "#e3e8ee"
TONE = {"crit": "#c8372d", "warn": "#b7791f", "ok": "#1f8a4c", "skip": "#66778a"}
FONT = "-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif"


def html_report(subject: str, assistant: str, when: str, took: Optional[float], groups: Dict[str, list],
                problems: List[str], cfg: dict) -> str:
    """The report as one self-contained page for mail clients: tables and inline styles,
    nothing fetched from anywhere, and a dark variant for clients that ask for one."""
    esc = htmllib.escape
    n = {k: len(v) for k, v in groups.items()}
    checked = n["crit"] + n["warn"] + n["ok"]
    plural = lambda count, one, many: "%d %s" % (count, one if count == 1 else many)
    if n["crit"]:
        headline = plural(n["crit"], "host is in a critical state", "hosts are in a critical state")
    elif n["warn"]:
        headline = plural(n["warn"], "host needs attention", "hosts need attention")
    else:
        headline = "All %s current" % plural(checked, "host is", "hosts are") if checked else "No hosts were checked"
    accent = TONE["crit" if n["crit"] else "warn" if n["warn"] else "ok"]
    warn_at, crit_at = float(cfg.get("disk_warn_percent", 90)), float(cfg.get("disk_crit_percent", 97))

    def figure(value, tone: Optional[str] = None, wide: bool = False) -> str:
        style = "color:%s;font-weight:600" % tone if tone else "color:%s" % MUTED
        return ('<td align="right" valign="top" class="rule%s" style="padding:11px 0 10px 14px;border-top:1px solid %s;font-size:14px;'
                'white-space:nowrap;font-variant-numeric:tabular-nums;%s">%s</td>'
                % (" wide" if wide else "", RULE, style, esc(str(value))))

    def host_row(h: dict, level: str) -> str:
        where = " · ".join(x for x in (h.get("group") or h.get("address") or "",
                                       (h.get("os") or "").replace("Oracle Linux Server", "OL")) if x)
        extra: List[Tuple[str, str]] = []                # (text, colour) under the name
        cells: List[str] = []
        if h.get("state") != "ok":
            extra.append(("No answer: %s" % (h.get("reason") or "unknown"), TONE["crit"]))
            cells = [figure("–"), figure("–", wide=True), figure("–"), figure("–"), figure("–", wide=True)]
        else:
            sec, upd, ks, disk = h.get("security"), h.get("updates"), h.get("ksplice"), h.get("disk") or {}
            if upd is None:
                why = (h.get("updates_error") or "unknown").strip()
                why = why[7:] if why.startswith("Error: ") else why
                why = why if len(why) <= 90 else why[:88].rstrip() + "…"
                extra.append((("Package check %s" % why) if why.startswith("not run") else "Package check failed: %s" % why, TONE["warn"]))
            cells.append(figure("?", TONE["warn"]) if sec is None else figure(sec, TONE["warn"] if sec else None))
            cells.append(figure("?", TONE["warn"], True) if upd is None else figure(upd, INK if upd else None, True))
            if not ks or not ks.get("installed"):
                cells.append(figure("–"))
            elif ks.get("pending") is None:
                cells.append(figure("?", TONE["warn"]))
                extra.append(("Ksplice has no update list", TONE["warn"]))
            else:
                waiting = ks["pending"] + (ks.get("user_pending") or 0)
                cells.append(figure(waiting, TONE["warn"] if waiting else None))
            if ks and ks.get("installed") and not ks.get("configured"):
                extra.append(("Ksplice has no access key", TONE["warn"]))
            pct = disk.get("percent")
            tone = None if pct is None else TONE["crit"] if pct >= crit_at else TONE["warn"] if pct >= warn_at else None
            cells.append(figure("–" if pct is None else "%d%%" % pct, tone))
            if tone and not (h.get("updates_error") or "").startswith("not run"):     # that line already says how little
                extra.append(("%s MB free on the root disk" % disk.get("free_mb"), tone))
            cells.append(figure("–" if h.get("uptime_days") is None else "%d d" % h["uptime_days"], wide=True))
        under = "".join('<div style="font-size:12px;line-height:17px;color:%s">%s</div>' % (color, esc(text)) for text, color in extra)
        return ('<tr><td class="rule" valign="top" style="padding:10px 0;border-top:1px solid %s">'
                '<div class="ink" style="font-size:15px;font-weight:600;color:%s"><span style="color:%s">&#9679;</span>&nbsp; %s</div>'
                '<div class="mute" style="font-size:12px;line-height:17px;color:%s">%s</div>%s</td>%s</tr>'
                % (RULE, INK, TONE[level], esc(h["name"]), MUTED, esc(where), under, "".join(cells)))

    def tile(count: int, label: str, tone: str) -> str:
        return ('<td class="tile" align="center" style="width:23.5%%;background:#f6f8fa;border-radius:8px;padding:14px 4px">'
                '<div style="font-size:28px;line-height:32px;font-weight:650;font-variant-numeric:tabular-nums;color:%s">%d</div>'
                '<div class="mute" style="font-size:12px;line-height:16px;color:%s">%s</div></td>'
                % (tone if count else MUTED, count, MUTED, esc(label)))

    gap = '<td style="width:2%;font-size:0;line-height:0">&nbsp;</td>'
    head_cell = lambda text, wide=False: ('<td align="right" class="mute%s" style="padding:0 0 6px 14px;font-size:12px;color:%s">%s</td>'
                                          % (" wide" if wide else "", MUTED, text))
    out = ['<!DOCTYPE html>', '<html lang="en"><head><meta charset="utf-8">',
           '<meta name="viewport" content="width=device-width, initial-scale=1">',
           '<meta name="color-scheme" content="light dark"><meta name="supported-color-schemes" content="light dark">',
           '<title>%s</title>' % esc(subject),
           '<style>@media (prefers-color-scheme: dark) { .bg { background:#0d1217 !important } '
           '.card { background:#161d25 !important; border-color:#27323d !important } .ink { color:#e8eef4 !important } '
           '.mute { color:#93a4b5 !important } .rule { border-color:#27323d !important } .tile { background:#1c252f !important } } '
           '@media (max-width: 620px) { .wide { display:none !important } .pad { padding-left:18px !important; padding-right:18px !important } }</style>',
           '</head><body class="bg" style="margin:0;padding:0;background:#eef1f5">',
           '<table role="presentation" width="100%%" cellspacing="0" cellpadding="0" class="bg" style="background:#eef1f5;font-family:%s">' % FONT,
           '<tr><td align="center" style="padding:28px 12px">',
           '<table role="presentation" width="680" cellspacing="0" cellpadding="0" class="card" style="width:100%%;max-width:680px;'
           'background:#ffffff;border:1px solid %s;border-top:4px solid %s;border-radius:12px">' % (RULE, accent),
           '<tr><td class="pad" style="padding:28px 34px 6px">',
           '<div class="mute" style="font-size:13px;color:%s">%s · daily server check</div>' % (MUTED, esc(assistant)),
           '<div class="ink" style="font-size:25px;line-height:31px;font-weight:650;color:%s;margin-top:6px">%s</div>' % (INK, esc(headline)),
           '<div class="mute" style="font-size:14px;line-height:20px;color:%s;margin-top:6px">%s%s</div>'
           % (MUTED, esc(when), (" · took %d min" % max(1, round(took / 60))) if took else ""),
           '</td></tr><tr><td class="pad" style="padding:18px 34px 6px">',
           '<table role="presentation" width="100%" cellspacing="0" cellpadding="0"><tr>',
           gap.join([tile(n["crit"], "Critical", TONE["crit"]), tile(n["warn"], "Needs attention", TONE["warn"]),
                     tile(n["ok"], "Current", TONE["ok"]), tile(n["skip"], "Not checked", MUTED)]),
           '</tr></table></td></tr>']
    for key, title in (("crit", "Critical"), ("warn", "Needs attention"), ("ok", "Current")):
        if not groups[key]:
            continue
        out += ['<tr><td class="pad" style="padding:22px 34px 0">',
                '<table role="presentation" width="100%" cellspacing="0" cellpadding="0">',
                '<tr><td style="padding:0 0 6px;font-size:14px;font-weight:650;color:%s">%s</td>%s</tr>'
                % (TONE[key], esc(title), head_cell("Security") + head_cell("Updates", True) + head_cell("Ksplice")
                   + head_cell("Disk") + head_cell("Uptime", True))]
        out += [host_row(h, level) for h, level, value, notes in groups[key]]
        out.append("</table></td></tr>")
    if groups["skip"]:
        out += ['<tr><td class="pad" style="padding:22px 34px 0">',
                '<div style="font-size:14px;font-weight:650;color:%s;padding-bottom:6px">Not checked</div>' % MUTED]
        for h, level, value, notes in groups["skip"]:
            out.append('<div class="rule mute" style="border-top:1px solid %s;padding:8px 0;font-size:13px;line-height:18px;color:%s">'
                       '<span class="ink" style="color:%s;font-weight:600">%s</span> &nbsp;%s<br>%s</div>'
                       % (RULE, MUTED, INK, esc(h["name"]), esc(h.get("group") or h.get("address") or ""), esc("; ".join(notes))))
        out.append("</td></tr>")
    if problems:
        out += ['<tr><td class="pad" style="padding:22px 34px 0">',
                '<div style="font-size:14px;font-weight:650;color:%s;padding-bottom:6px">Trouble finding hosts</div>' % TONE["warn"]]
        out += ['<div class="mute" style="font-size:13px;line-height:18px;color:%s">%s</div>' % (MUTED, esc(p)) for p in problems]
        out.append("</td></tr>")
    reboot = [h["name"] for key in ("crit", "warn", "ok") for h, level, value, notes in groups[key] if h.get("reboot")]
    if reboot:
        out.append('<tr><td class="pad mute" style="padding:22px 34px 0;font-size:13px;line-height:19px;color:%s">'
                   'A reboot is recommended on %s: %s.</td></tr>' % (MUTED, plural(len(reboot), "host", "hosts"), esc(", ".join(reboot))))
    out += ['<tr><td class="pad mute" style="padding:26px 34px 28px;font-size:12px;line-height:18px;color:%s">' % MUTED,
            'Security and Updates count the packages waiting; Ksplice counts the live kernel updates waiting; Disk is the root '
            'filesystem. The check only reads: no host was changed.',
            '</td></tr></table></td></tr></table></body></html>']
    return "\n".join(out)



# --------------------------------------------------------------------------- the daily check
class Infrastructure:
    def __init__(self, cfg: dict, run: Optional[Callable] = None, clock: Callable[[], float] = time.time,
                 directory=None, send: Optional[Callable] = None):
        self.all = cfg
        self.cfg = cfg.get("infrastructure") or {}
        self.enabled = bool(self.cfg.get("enabled"))
        hh, _, mm = str(self.cfg.get("at", "06:30")).partition(":")
        self.at = (int(hh), int(mm or 0))
        self.run_cmd = run or run_command
        self.clock = clock
        self.send = send or smtp_send
        self.path = (Path(directory) if directory else DIR) / "infra.json"
        self.hosts: List[dict] = []
        self.problems: List[str] = []
        self.checked: Optional[float] = None       # when the last complete check finished
        self.attempted: Optional[float] = None     # when the last check started
        self.took: Optional[float] = None
        self.running = False
        self._mtime = 0.0
        self._load()

    # --- state ---------------------------------------------------------------------
    def _load(self) -> None:
        try:
            st = json.loads(self.path.read_text())
            self._mtime = self.path.stat().st_mtime
        except (OSError, ValueError):
            return
        self.hosts, self.problems = st.get("hosts", []), st.get("problems", [])
        self.checked, self.attempted, self.took = st.get("checked"), st.get("attempted"), st.get("took")

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"checked": self.checked, "attempted": self.attempted, "took": self.took,
                                   "problems": self.problems, "hosts": self.hosts}, indent=1))
        tmp.replace(self.path)
        self._mtime = self.path.stat().st_mtime

    def reload_if_changed(self) -> None:
        """A check run from the command line wrote a newer result."""
        try:
            if not self.running and self.path.stat().st_mtime > self._mtime:
                self._load()
        except OSError:
            pass

    # --- checking --------------------------------------------------------------------
    def targets(self) -> List[dict]:
        out = [{"name": h.get("name") or h["host"], "group": h.get("group", ""), "address": h["host"], "user": h.get("user")}
               for h in self.cfg.get("hosts") or []]
        ocfg = self.cfg.get("oci") or {}
        if ocfg.get("profiles"):
            renames = self.cfg.get("names") or {}         # shown under another name: profile/instance or instance
            for t in discover(list(ocfg["profiles"]), ocfg.get("cli") or find_cli(), self.run_cmd, self.problems):
                t["name"] = renames.get("%s/%s" % (t["profile"], t["name"])) or renames.get(t["name"]) or t["name"]
                out.append(t)
        skip = set(self.cfg.get("skip") or [])
        return [t for t in out if t["name"] not in skip]

    def check(self, t: dict) -> dict:
        h = {"name": t["name"], "group": t.get("group", ""), "address": t.get("address")}
        if not t.get("address"):
            return dict(h, state="skipped", reason="no public address")
        scfg = self.cfg.get("ssh") or {}
        cmd = ssh_command(t["address"], t.get("user") or scfg.get("user"), scfg.get("identity"), scfg.get("options"))
        try:
            script = "MIN_FREE_MB=%d\n" % int(self.cfg.get("min_free_mb", 2000)) + REMOTE
            rc, out, err = self.run_cmd(cmd, script, float(self.cfg.get("host_timeout_seconds", 1200)))
        except Exception as e:                       # includes the timeout
            return dict(h, state="unreachable", reason=str(e)[:200])
        try:
            return dict(h, state="ok", **parse(out))
        except ValueError:
            return dict(h, state="unreachable", reason=last_line(err) or "no usable answer (exit %d)" % rc)

    def check_all(self) -> List[dict]:
        """Find the hosts and ask each one (blocking: minutes). Keeps and saves the result."""
        self.attempted = started = self.clock()
        self.running, self.problems = True, []
        try:
            before = {(h["name"], h.get("group", "")): h for h in self.hosts}
            targets = self.targets()
            with ThreadPoolExecutor(max_workers=max(1, int(self.cfg.get("parallel", 8)))) as pool:
                results = list(pool.map(self.check, targets))
            now = self.clock()
            for h in results:
                old = before.get((h["name"], h["group"])) or {}
                if h["state"] == "ok":
                    h["last_ok"] = now
                elif old.get("last_ok"):
                    h["last_ok"] = old["last_ok"]
            self.hosts = sorted(results, key=lambda h: (h["name"].lower(), h["group"]))
            self.checked, self.took = now, round(now - started)
            self._save()
        finally:
            self.running = False
        log.info("servers: %s", self.report()[0])
        return self.hosts

    def due(self, now: dt.datetime) -> bool:
        """Once a day from the set time on; a morning the Mac missed is caught up later."""
        at = now.replace(hour=self.at[0], minute=self.at[1], second=0, microsecond=0)
        if now < at or (self.checked and self.checked >= at.timestamp()):
            return False
        failed = self.attempted and self.attempted > (self.checked or 0)
        return not (failed and now.timestamp() - self.attempted < RETRY_S)

    async def run(self, every: float = 60, start_delay: float = 90) -> None:
        await asyncio.sleep(start_delay)
        while True:
            try:
                self.reload_if_changed()
                if self.due(dt.datetime.now()):
                    await asyncio.to_thread(self.check_all)
                    await asyncio.to_thread(self.mail)
                    if (self.cfg.get("update") or {}).get("enabled"):
                        await self.update_after_check()
            except Exception:
                log.exception("server check failed; trying again in %d minutes", RETRY_S // 60)
            await asyncio.sleep(every)

    async def update_after_check(self) -> None:
        """infrastructure.update: once the check is mailed, update the hosts and mail what was done.
        Never retried the same day: a second run could start on a host still finishing the first."""
        import infra_update
        try:
            await asyncio.to_thread(infra_update.Updater(self).run_and_mail)
        except Exception:
            log.exception("server update failed")

    # --- what it found -----------------------------------------------------------------
    def judged(self) -> List[Tuple[dict, str, str, List[str]]]:
        rows = [(h,) + assess(h, self.cfg) for h in self.hosts]
        return sorted(rows, key=lambda r: (ORDER[r[1]], r[0]["name"].lower(), r[0].get("group", "")))

    def status(self, now: dt.datetime) -> dict:
        """For the display: hosts worst first, each with a level and a short value."""
        rows = self.judged()
        counts = {k: sum(1 for r in rows if r[1] == k) for k in ("crit", "warn", "ok", "skip")}
        out: dict = {"hosts": [{"name": h["name"], "level": level, "value": value, "note": " · ".join(notes)}
                               for h, level, value, notes in rows if level != "skip"],
                     "counts": counts, "running": self.running, "stale": False}
        if self.checked:
            out["checked"] = dt.datetime.fromtimestamp(self.checked).strftime("%-I:%M %p")
            out["checked_at"] = self.checked
            out["stale"] = now.timestamp() - self.checked > STALE_S
        return out

    def report(self) -> Tuple[str, str, str]:
        """(subject, plain text, HTML) of the last check."""
        rows = self.judged()
        groups = {k: [r for r in rows if r[1] == k] for k in ORDER}
        parts = []
        if groups["crit"]:
            parts.append("%d critical" % len(groups["crit"]))
        if groups["warn"]:
            parts.append("%d need%s attention" % (len(groups["warn"]), "s" if len(groups["warn"]) == 1 else ""))
        if groups["ok"]:
            parts.append("%d current" % len(groups["ok"]))
        subject = "Servers: " + (", ".join(parts) or "no hosts checked")
        when = dt.datetime.fromtimestamp(self.checked).strftime("%A %-d %B %Y, %-I:%M %p") if self.checked else "never"
        head = "Server patch check, %s%s" % (when, (" (took %d min)" % max(1, round(self.took / 60))) if self.took else "")
        titles = (("crit", "Critical"), ("warn", "Needs attention"), ("ok", "Current"), ("skip", "Not checked"))
        text = [head, ""]
        for key, title in titles:
            if not groups[key]:
                continue
            text.append("%s (%d)" % (title, len(groups[key])))
            for h, level, value, notes in groups[key]:
                where = h.get("group") or h.get("address") or ""
                what = " %s" % h["os"].replace("Oracle Linux Server", "OL") if h.get("os") else ""
                text.append("  %s%s%s" % (h["name"], (" [%s]" % where) if where else "", what))
                text.append("      %s" % "; ".join(notes))
            text.append("")
        if self.problems:
            text += ["Trouble finding hosts"] + ["  " + p for p in self.problems] + [""]
        page = html_report(subject, self.all.get("assistant_name", "Hearth"), when, self.took, groups, self.problems, self.cfg)
        return subject, "\n".join(text), page

    def recipients(self) -> List[str]:
        ecfg = self.cfg.get("email") or {}
        if ecfg.get("enabled") is False:
            return []
        to = ecfg.get("to") or (self.all.get("email_reports") or {}).get("to") or []
        return [to] if isinstance(to, str) else list(to)

    def mail(self) -> bool:
        """Send the report of the last check. False when nobody is set to receive it."""
        to = self.recipients()
        if not to:
            log.warning("server report not mailed: set infrastructure.email.to (or email_reports.to)")
            return False
        subject, text, html = self.report()
        self.send(subject, text, html, to)
        log.info("server report mailed to %d address(es): %s", len(to), subject)
        return True

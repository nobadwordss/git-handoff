"""Machine layer: host facts that matter for upkeep, read without sudo.

Each group is collected independently; a failing command marks only its own
group as an error. Values that change on every run (memory use, load, uptime,
exact public IPs, ephemeral port numbers) are left out or normalized so the
change report stays readable.
"""

from __future__ import annotations

import ipaddress
import json
import os
import subprocess
import tempfile

from .core import count_label, dir_bytes as _dir_bytes, mib as _mib

NAME = "machine"

EPHEMERAL = range(32768, 61000)
DISK_WARN_PCT = 85
BROAD_PORTS = 1000  # a zone opening this many ports is effectively wide open
HOME_TOP_MIB = 100
HOME_CHILD_MIB = 500
HOME_CHILD_PARENTS = (".local/share", ".local/opt", ".local/state", ".cache", ".config")
SKIP_FS = ("tmpfs", "devtmpfs", "efivarfs", "overlay", "squashfs")


def _run(*cmd: str, ok_codes=(0,), env_extra: dict | None = None) -> str:
    env = dict(os.environ, LC_ALL="C", LANG="C", **(env_extra or {}))
    r = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=60)
    if r.returncode not in ok_codes:
        raise RuntimeError(f"{cmd[0]} exited {r.returncode}: {r.stderr.strip()[:200]}")
    return r.stdout


# ---------- parsers (pure, tested with sample output) ----------

def parse_os_release(text: str) -> dict:
    out = {}
    for line in text.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k] = v.strip().strip("'\"")
    return out


def parse_df(text: str) -> dict:
    """Parse `df -P -T -k`. The warning uses df's own Capacity (which accounts for
    reserved blocks); flooring to 5% keeps small churn out of the change report
    while keeping a threshold that is a multiple of 5 exact."""
    mounts = {}
    for line in text.splitlines()[1:]:
        parts = line.split(None, 6)  # the mount point may contain spaces
        if len(parts) < 7 or parts[1] in SKIP_FS or not parts[5].endswith("%"):
            continue
        fs, size_k, pct, mount = parts[1], int(parts[2]), int(parts[5].rstrip("%")), parts[6]
        mounts[mount] = {"fs": fs, "size_gib": round(size_k / 1024 / 1024), "used_pct": pct // 5 * 5}
    return mounts


def addr_class(addr: str) -> str | None:
    """Classify a listening address; None means loopback or multicast (ignored)."""
    a = addr.split("%", 1)[0].strip("[]")
    if a in ("*", "0.0.0.0", "::"):
        return "any"
    try:
        ip = ipaddress.ip_address(a)
    except ValueError:
        return "unknown"
    if ip.is_loopback or ip.is_multicast:
        return None
    if ip in ipaddress.ip_network("100.64.0.0/10") or ip in ipaddress.ip_network("fd7a:115c:a1e0::/48"):
        return "tailscale"
    if ip.is_link_local:
        return "link-local"
    if ip.is_private:
        return "private"
    return "public"


def parse_ss(text: str) -> dict:
    listeners = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 5:
            continue
        proto, local = parts[0], parts[4]  # `ss -tulnH` columns: Netid State Recv-Q Send-Q Local Peer
        addr, _, port = local.rpartition(":")
        cls = addr_class(addr)
        if cls is None or not port.isdigit():
            continue
        ephemeral = int(port) in EPHEMERAL
        if ephemeral and proto == "udp":
            continue  # unconnected client sockets come and go; they are not services
        key = f"{proto}/{'ephemeral' if ephemeral else port}@{cls}"
        listeners[key] = listeners.get(key, 0) + 1
    return dict(sorted(listeners.items()))


def parse_zone(text: str) -> dict:
    zone = {}
    for line in text.splitlines():
        line = line.strip()
        for field in ("target", "services", "ports", "sources"):
            if line.startswith(field + ":"):
                value = line.split(":", 1)[1].split()
                zone[field] = value[0] if field == "target" and value else sorted(value)
    return zone


def parse_active_zones(text: str) -> dict:
    zones, current = {}, None
    for line in text.splitlines():
        if not line.startswith(" ") and line.strip():
            current = line.split()[0]
            zones[current] = {"interfaces": [], "sources": []}
        elif current and ":" in line:
            field, _, value = line.strip().partition(":")
            if field in ("interfaces", "sources"):
                zones[current][field] = sorted(value.split())
    return zones


def split_terse(line: str) -> list[str]:
    """Split one `nmcli -t` line on unescaped colons."""
    fields, cur, i = [], "", 0
    while i < len(line):
        if line[i] == "\\" and i + 1 < len(line):
            cur += line[i + 1]
            i += 2
            continue
        if line[i] == ":":
            fields.append(cur)
            cur = ""
        else:
            cur += line[i]
        i += 1
    fields.append(cur)
    return fields


def open_port_count(ports: list[str]) -> int:
    """Number of ports a zone opens through its port rules, e.g. 1025-65535/tcp -> 64511."""
    total = 0
    for rule in ports:
        span = rule.split("/", 1)[0]
        lo, _, hi = span.partition("-")
        if lo.isdigit():
            total += (int(hi) if hi.isdigit() else int(lo)) - int(lo) + 1
    return total


# ---------- collectors ----------

def system() -> dict:
    with open("/etc/os-release", encoding="utf-8") as f:
        osr = parse_os_release(f.read())
    info = {
        "os": osr.get("PRETTY_NAME"),
        "os_support_end": osr.get("SUPPORT_END"),
        "kernel": os.uname().release,
        "session": os.environ.get("XDG_SESSION_TYPE"),
    }
    for key, cmd, parse in (
        ("gnome_shell", ("gnome-shell", "--version"), lambda s: s.split()[-1]),
        ("selinux", ("getenforce",), str.strip),
        ("secure_boot", ("mokutil", "--sb-state"), lambda s: s.split()[1] if s.startswith("SecureBoot") else s.strip()),
        ("nvidia_driver", ("modinfo", "-F", "version", "nvidia"), str.strip),
    ):
        try:
            info[key] = parse(_run(*cmd)) or None
        except (OSError, RuntimeError, IndexError):
            info[key] = None
    return info


def disks() -> dict:
    return parse_df(_run("df", "-P", "-T", "-k"))


def services() -> dict:
    out = {}
    for scope, extra in (("system", ()), ("user", ("--user",))):
        text = _run("systemctl", *extra, "--failed", "--no-legend", "--plain")
        out[scope] = sorted(line.split()[0] for line in text.splitlines() if line.strip())
    return out


def listeners() -> dict:
    return parse_ss(_run("ss", "-tulnH"))


def firewall() -> dict:
    state = _run("firewall-cmd", "--state", ok_codes=(0, 252)).strip() or "not running"
    if state != "running":
        return {"state": state}
    default = _run("firewall-cmd", "--get-default-zone").strip()
    zones = {}
    for name, bound in parse_active_zones(_run("firewall-cmd", "--get-active-zones")).items():
        zones[name] = parse_zone(_run("firewall-cmd", f"--zone={name}", "--list-all")) | bound
    if default not in zones:
        zones[default] = parse_zone(_run("firewall-cmd", f"--zone={default}", "--list-all")) | {"interfaces": [], "sources": []}

    # Which zone each device really uses now; None means it falls back to the default zone.
    interfaces = {}
    for line in _run("nmcli", "-t", "-f", "DEVICE,TYPE,STATE", "device").splitlines():
        dev, typ, st = (split_terse(line) + ["", ""])[:3]
        if not dev or typ == "loopback":
            continue
        zone = _run("firewall-cmd", f"--get-zone-of-interface={dev}", ok_codes=(0, 2)).strip()
        interfaces[dev] = {"type": typ, "state": st.split(" ")[0], "zone": None if zone in ("", "no zone") else zone}

    # The zone a device gets when it connects comes from its NetworkManager profile.
    profiles = {}  # keyed by UUID: two profiles may share a name
    for line in _run("nmcli", "-t", "-f", "UUID,NAME,TYPE", "connection", "show").splitlines():
        uuid, name, typ = (split_terse(line) + ["", ""])[:3]
        if typ not in ("802-3-ethernet", "802-11-wireless"):
            continue
        zone = _run("nmcli", "-g", "connection.zone", "connection", "show", "uuid", uuid).strip()
        profiles[uuid] = {"name": name, "type": "wifi" if typ == "802-11-wireless" else "ethernet", "zone": zone or None}

    return {"state": state, "default_zone": default, "active_zones": zones,
            "interfaces": interfaces, "nm_profiles": profiles}


def parse_check_upgrade(text: str) -> int:
    """Count distinct packages in `dnf5 check-upgrade --json` across all sections."""
    data = json.loads(text or "{}")
    return len({(p.get("name"), p.get("arch")) for pkgs in data.values() for p in pkgs})


def packages() -> dict:
    # dnf5 writes a user log to $XDG_STATE_HOME/dnf5.log even for queries; give it
    # a throwaway state dir. -C keeps every call on the existing cache (no network).
    with tempfile.TemporaryDirectory(prefix="git-handoff-dnf5-") as state:
        def dnf(*args, ok_codes=(0,)):
            return _run("dnf5", *args, "-q", "-C", ok_codes=ok_codes, env_extra={"XDG_STATE_HOME": state})
        repos = [l.split()[0] for l in dnf("repolist", "--enabled").splitlines()[1:] if l.strip()]
        extras = dnf("repoquery", "--extras", "--qf", "%{name}\n").split()
        updates = parse_check_upgrade(dnf("check-upgrade", "--json", ok_codes=(0, 100)))
    try:
        flatpaks = sorted(_run("flatpak", "list", "--app", "--columns=application").split())
    except FileNotFoundError:
        flatpaks = []  # flatpak not installed; any other failure fails this group
    return {
        "repos": sorted(repos),
        "without_repo": sorted(n for n in extras if not n.startswith("kmod-")),
        "updates_cached": updates,
        "flatpak_apps": flatpaks,
        "snap": any(os.access(os.path.join(p, "snap"), os.X_OK) for p in os.environ.get("PATH", "").split(":") if p),
    }


def extensions() -> dict:
    return {"enabled": sorted(_run("gnome-extensions", "list", "--enabled").split())}


def home(root: str | None = None) -> dict:
    root = root or os.path.expanduser("~")
    sizes = {}
    for name in sorted(os.listdir(root)):
        path = os.path.join(root, name)
        if not name.startswith(".") or os.path.islink(path) or not os.path.isdir(path):
            continue
        size = _mib(_dir_bytes(path))
        if size >= HOME_TOP_MIB:
            sizes[name] = size
    for parent in HOME_CHILD_PARENTS:
        base = os.path.join(root, parent)
        if not os.path.isdir(base):
            continue
        for name in sorted(os.listdir(base)):
            path = os.path.join(base, name)
            if os.path.islink(path) or not os.path.isdir(path):
                continue
            size = _mib(_dir_bytes(path))
            if size >= HOME_CHILD_MIB:
                sizes[f"{parent}/{name}"] = size
    bin_dir = os.path.join(root, ".local", "bin")
    local_bin = {}
    if os.path.isdir(bin_dir):
        for name in sorted(os.listdir(bin_dir)):
            path = os.path.join(bin_dir, name)
            if os.path.islink(path):
                target = os.readlink(path)
                local_bin[name] = target if os.path.exists(path) else f"BROKEN -> {target}"
            else:
                local_bin[name] = "file"
    return {"sizes_mib": sizes, "local_bin": local_bin}


GROUPS = {
    "system": system, "disks": disks, "services": services, "listeners": listeners,
    "firewall": firewall, "packages": packages, "extensions": extensions, "home": home,
}


def collect(config: dict) -> dict:
    items = {}
    for name, fn in GROUPS.items():
        try:
            items[name] = {"kind": name, "data": fn()}
        except Exception as e:  # one broken probe must not hide the others
            items[name] = {"kind": "error", "error": f"{type(e).__name__}: {e}"[:300]}
        items[name]["policy"] = _policy_view(name, config)
    return items


def _policy_view(group: str, config: dict) -> dict:
    """Store the policy that applied, so attention stays reproducible from the snapshot."""
    if group == "extensions":
        return {"allowed": sorted(config.get("extension_allowlist", []))} if "extension_allowlist" in config else {}
    if group == "packages":
        return {k: config[k] for k in ("allow_flatpak", "allow_snap") if k in config}
    return {}


# ---------- interpretation ----------

def attention(item: dict) -> list[str]:
    if item.get("kind") == "error":
        return [f"Check failed: {item.get('error')}"]
    kind, data, policy = item["kind"], item["data"], item.get("policy", {})
    flags = []
    if kind == "system":
        if data.get("selinux") and data["selinux"] != "Enforcing":
            flags.append(f"SELinux mode: {data['selinux']}")
        if data.get("secure_boot") and data["secure_boot"] != "enabled":
            flags.append(f"Secure Boot: {data['secure_boot']}")
    elif kind == "disks":
        for mount, d in data.items():
            if d["used_pct"] >= DISK_WARN_PCT:
                flags.append(f"{mount} is {d['used_pct']}% full")
    elif kind == "services":
        for scope, units in data.items():
            if units:
                flags.append(f"Failed {scope} units: " + ", ".join(units))
    elif kind == "firewall":
        if data.get("state") != "running":
            flags.append(f"Firewall state: {data.get('state')}")
        else:
            default = data.get("default_zone")
            zone = data.get("active_zones", {}).get(default, {})
            ports = zone.get("ports", [])
            accepts_all = zone.get("target") == "ACCEPT"
            if accepts_all or open_port_count(ports) >= BROAD_PORTS:
                inherit = [f"{dev} ({v['type']}, {v['state']})" for dev, v in data.get("interfaces", {}).items() if v["zone"] is None]
                inherit += [f"profile '{v['name']}'" for v in data.get("nm_profiles", {}).values() if v["zone"] is None]
                rule = "accepts all traffic (target=ACCEPT)" if accepts_all else f"opens {', '.join(ports)}"
                note = f"The default firewall zone '{default}' {rule}."
                if inherit:
                    note += " Inherited by " + ", ".join(inherit) + "."
                note += " New connections also use this zone unless assigned another."
                flags.append(note)
    elif kind == "packages":
        if data["without_repo"]:
            flags.append("Installed RPMs missing from enabled repositories: " + ", ".join(data["without_repo"]))
        if data["flatpak_apps"] and policy.get("allow_flatpak") is False:
            flags.append(f"{count_label(len(data['flatpak_apps']), 'Flatpak app')} installed despite local policy")
        if data["snap"] and policy.get("allow_snap") is False:
            flags.append("The snap command is available despite local policy")
    elif kind == "extensions":
        if "allowed" in policy:
            extra = [e for e in data["enabled"] if e not in policy["allowed"]]
            if extra:
                flags.append("Enabled GNOME extensions outside the allowlist: " + ", ".join(extra))
    elif kind == "home":
        broken = [n for n, t in data["local_bin"].items() if t.startswith("BROKEN")]
        if broken:
            flags.append("Broken symlinks in ~/.local/bin: " + ", ".join(broken))
    return flags


def summary(item: dict) -> str:
    if item.get("kind") == "error":
        return "Check failed"
    kind, d = item["kind"], item["data"]
    if kind == "system":
        return (f"{d.get('os') or 'Unknown OS'} · kernel {d.get('kernel') or 'unknown'} · "
                f"GNOME {d.get('gnome_shell') or 'unknown'} · session {d.get('session') or 'unknown'} · "
                f"SELinux {d.get('selinux') or 'unknown'} · Secure Boot {d.get('secure_boot') or 'unknown'} · "
                f"NVIDIA driver {d.get('nvidia_driver') or 'unknown'}")
    if kind == "disks":
        return " · ".join(f"{m} {v['used_pct']}% of {v['size_gib']} GiB used" for m, v in d.items()) or "No matching filesystems"
    if kind == "services":
        n = sum(len(v) for v in d.values())
        return count_label(n, "failed systemd unit") if n else "No failed systemd units"
    if kind == "listeners":
        return f"{count_label(sum(d.values()), 'non-loopback listener')}: " + ", ".join(d) if d else "No non-loopback listeners"
    if kind == "firewall":
        if d.get("state") != "running":
            return f"Firewall state: {d.get('state')}"
        zones = " · ".join(f"{z}{' (default)' if z == d.get('default_zone') else ''}: "
                           f"{', '.join(v.get('services', []) + v.get('ports', [])) or 'no listed services or ports'}"
                           for z, v in d["active_zones"].items())
        devs = ", ".join(f"{dev} → {v['zone'] or 'default'}" for dev, v in d.get("interfaces", {}).items())
        return f"{zones} | Interfaces: {devs or 'none'}"
    if kind == "packages":
        return (f"{count_label(len(d['repos']), 'enabled repository', 'enabled repositories')} · "
                f"{count_label(len(d['without_repo']), 'RPM')} missing from enabled repositories · "
                f"{count_label(d['updates_cached'], 'available update')} (cached) · "
                f"{count_label(len(d['flatpak_apps']), 'Flatpak app')} · snap {'available' if d['snap'] else 'unavailable'}")
    if kind == "extensions":
        return ", ".join(d["enabled"]) or "No enabled GNOME extensions"
    if kind == "home":
        top = sorted(d["sizes_mib"].items(), key=lambda kv: -kv[1])[:5]
        if not top:
            return "No directories above the size threshold"
        return "Largest directories: " + ", ".join(f"~/{k} ({v / 1024:.1f} GiB)" if v >= 1024 else f"~/{k} ({v} MiB)" for k, v in top)
    return ""

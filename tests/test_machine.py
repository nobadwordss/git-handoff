import os
import tempfile
import unittest
from unittest import mock

from git_handoff import machine

# Synthetic command output. The public listener uses a public DNS address solely
# to exercise ipaddress.is_private; these parser tests never open a socket.
DF = """Filesystem     Type   1024-blocks      Used  Available Capacity Mounted on
/dev/vda1      btrfs    104857600  20971520   83886080      20% /
/dev/vda2      ext4       2097152   1887437     209715      90% /boot
tmpfs          tmpfs      1000000      1000     999000       1% /tmp
/dev/vdb1      ext4          1000       870        130      87% /mnt/Backup A
/dev/vdc1      ext4          1000       840        160      84% /mnt/Backup B
"""

SS = """udp UNCONN 0 0 0.0.0.0:50000 0.0.0.0:*
udp UNCONN 0 0 0.0.0.0:1900 0.0.0.0:*
udp UNCONN 0 0 127.0.0.1:53 0.0.0.0:*
udp UNCONN 0 0 8.8.8.8:3702 0.0.0.0:*
udp UNCONN 0 0 239.255.255.250:3702 0.0.0.0:*
udp UNCONN 0 0 [fe80::1]%eth0:3702 [::]:*
udp UNCONN 0 0 [::]:50001 [::]:*
tcp LISTEN 0 511 100.64.0.1:8080 0.0.0.0:*
tcp LISTEN 0 4096 127.0.0.53%lo:53 0.0.0.0:*
tcp LISTEN 0 4096 0.0.0.0:5355 0.0.0.0:*
tcp LISTEN 0 4096 [::]:5355 [::]:*
tcp LISTEN 0 4096 [fd7a:115c:a1e0::1]%tailscale0:50002 [::]:*
"""

ZONES = """demo-wired
  interfaces: eth0
FedoraWorkstation (default)
"""

ZONE = """demo-wired (active)
  target: default
  interfaces: eth0
  services: ssh dhcpv6-client samba-client
  ports: 41641/udp
  sources: 10.0.0.0/24
  rich rules:
"""


class ParserTests(unittest.TestCase):
    def test_df_uses_capacity_keeps_spaces_and_skips_virtual_fs(self):
        self.assertEqual(machine.parse_df(DF), {
            "/": {"fs": "btrfs", "size_gib": 100, "used_pct": 20},
            "/boot": {"fs": "ext4", "size_gib": 2, "used_pct": 90},
            "/mnt/Backup A": {"fs": "ext4", "size_gib": 0, "used_pct": 85},
            "/mnt/Backup B": {"fs": "ext4", "size_gib": 0, "used_pct": 80},
        })

    def test_ss_normalizes_addresses_and_ephemeral_ports(self):
        self.assertEqual(machine.parse_ss(SS), {
            "tcp/5355@any": 2,
            "tcp/8080@tailscale": 1,
            "tcp/ephemeral@tailscale": 1,
            "udp/1900@any": 1,
            "udp/3702@link-local": 1,
            "udp/3702@public": 1,
        })

    def test_firewall_zone_parsing(self):
        self.assertEqual(machine.parse_active_zones(ZONES + "trusted\n  sources: 100.64.0.0/10\n"), {
            "demo-wired": {"interfaces": ["eth0"], "sources": []},
            "FedoraWorkstation": {"interfaces": [], "sources": []},
            "trusted": {"interfaces": [], "sources": ["100.64.0.0/10"]}})
        self.assertEqual(machine.parse_zone(ZONE), {
            "target": "default", "services": ["dhcpv6-client", "samba-client", "ssh"],
            "ports": ["41641/udp"], "sources": ["10.0.0.0/24"]})

    def test_check_upgrade_counts_distinct_packages(self):
        text = '{"Upgrades": [{"name": "a", "arch": "x86_64", "evr": "2"}, {"name": "b", "arch": "noarch", "evr": "3"}],' \
               ' "Obsoleting packages": [{"name": "a", "arch": "x86_64", "evr": "2"}]}'
        self.assertEqual(machine.parse_check_upgrade(text), 2)
        self.assertEqual(machine.parse_check_upgrade("{}"), 0)


class FirewallHelperTests(unittest.TestCase):
    def test_split_terse_handles_escaped_colons(self):
        self.assertEqual(machine.split_terse(r"유선 연결 1:802-3-ethernet"), ["유선 연결 1", "802-3-ethernet"])
        self.assertEqual(machine.split_terse(r"cafe\:5G:802-11-wireless"), ["cafe:5G", "802-11-wireless"])

    def test_open_port_count(self):
        self.assertEqual(machine.open_port_count(["41641/udp"]), 1)
        self.assertEqual(machine.open_port_count(["1025-65535/tcp", "1025-65535/udp"]), 2 * 64511)


class AttentionTests(unittest.TestCase):
    def item(self, kind, data, policy=None):
        return {"kind": kind, "data": data, "policy": policy or {}}

    def test_disk_and_failed_units(self):
        self.assertEqual(machine.attention(self.item("disks", machine.parse_df(DF))),
                         ["/boot is 90% full", "/mnt/Backup A is 85% full"])
        self.assertEqual(machine.attention(self.item("services", {"system": ["a.service"], "user": []})),
                         ["Failed system units: a.service"])

    def test_extension_allowlist_only_when_configured(self):
        data = {"enabled": ["background-logo@fedorahosted.org", "new@x"]}
        self.assertEqual(machine.attention(self.item("extensions", data)), [])
        self.assertEqual(machine.attention(self.item("extensions", data, {"allowed": ["background-logo@fedorahosted.org"]})),
                         ["Enabled GNOME extensions outside the allowlist: new@x"])

    def test_packages_policy(self):
        data = {"repos": [], "without_repo": ["example-package"], "updates_cached": 0, "flatpak_apps": ["org.x.App"], "snap": False}
        self.assertEqual(machine.attention(self.item("packages", data)),
                         ["Installed RPMs missing from enabled repositories: example-package"])
        self.assertIn("1 Flatpak app installed despite local policy",
                      machine.attention(self.item("packages", data, {"allow_flatpak": False})))

    def test_broad_default_zone_lists_inheritors(self):
        data = {"state": "running", "default_zone": "FedoraWorkstation",
                "active_zones": {"FedoraWorkstation": {"interfaces": [], "ports": ["1025-65535/tcp"]},
                                 "demo-wired": {"interfaces": ["eth0"], "ports": ["41641/udp"]}},
                "interfaces": {"eth0": {"type": "ethernet", "state": "connected", "zone": "demo-wired"},
                               "wlan0": {"type": "wifi", "state": "unavailable", "zone": None}},
                "nm_profiles": {"u1": {"name": "cafe", "type": "wifi", "zone": None},
                                "u2": {"name": "cafe", "type": "wifi", "zone": "demo-wired"},
                                "u3": {"name": "유선 연결 1", "type": "ethernet", "zone": "demo-wired"}}}
        flags = machine.attention(self.item("firewall", data))
        self.assertEqual(len(flags), 1)
        self.assertIn("The default firewall zone 'FedoraWorkstation' opens 1025-65535/tcp", flags[0])
        self.assertIn("wlan0 (wifi, unavailable)", flags[0])
        self.assertIn("profile 'cafe'", flags[0])
        self.assertNotIn("eth0", flags[0])

    def test_trusted_default_zone_is_broad_without_ports(self):
        data = {"state": "running", "default_zone": "trusted",
                "active_zones": {"trusted": {"interfaces": [], "sources": [], "target": "ACCEPT", "ports": []}},
                "interfaces": {"wlan0": {"type": "wifi", "state": "unavailable", "zone": None}}, "nm_profiles": {}}
        flags = machine.attention(self.item("firewall", data))
        self.assertEqual(len(flags), 1)
        self.assertIn("accepts all traffic (target=ACCEPT)", flags[0])

    def test_narrow_default_zone_is_quiet(self):
        data = {"state": "running", "default_zone": "demo-wired",
                "active_zones": {"demo-wired": {"interfaces": ["eth0"], "ports": ["41641/udp"]}},
                "interfaces": {"wlan0": {"type": "wifi", "state": "unavailable", "zone": None}}, "nm_profiles": {}}
        self.assertEqual(machine.attention(self.item("firewall", data)), [])

    def test_error_group_is_flagged(self):
        self.assertEqual(machine.attention({"kind": "error", "error": "boom"}), ["Check failed: boom"])


class CollectTests(unittest.TestCase):
    def test_one_failing_group_does_not_hide_others(self):
        def fake_run(*cmd, ok_codes=(0,), env_extra=None):
            if cmd[0] == "df":
                return DF
            raise RuntimeError("missing")
        fake_home = mock.Mock(return_value={"sizes_mib": {}, "local_bin": {}})
        with mock.patch.object(machine, "_run", fake_run), mock.patch.dict(machine.GROUPS, {"home": fake_home}):
            items = machine.collect({"extension_allowlist": ["a"]})
        fake_home.assert_called_once()
        self.assertEqual(items["disks"]["kind"], "disks")
        self.assertEqual(items["services"]["kind"], "error")
        self.assertEqual(items["extensions"]["policy"], {"allowed": ["a"]})

    def test_dnf5_runs_cache_only_with_private_state_dir(self):
        calls = []
        def fake_run(*cmd, ok_codes=(0,), env_extra=None):
            calls.append((cmd, env_extra))
            if cmd[0] == "flatpak":
                raise FileNotFoundError("flatpak")
            return {"repolist": "repo id  repo name\nfedora  Fedora\n", "repoquery": "example-package\nkmod-nvidia-x\n",
                    "check-upgrade": "{}"}[cmd[1]]
        with mock.patch.object(machine, "_run", fake_run):
            data = machine.packages()
        dnf_calls = [(c, e) for c, e in calls if c[0] == "dnf5"]
        self.assertEqual(len(dnf_calls), 3)
        home_state = os.path.expanduser("~/.local/state")
        for cmd, env in dnf_calls:
            self.assertIn("-C", cmd)
            self.assertTrue(env["XDG_STATE_HOME"].startswith(tempfile.gettempdir()))
            self.assertNotEqual(env["XDG_STATE_HOME"], home_state)
        self.assertFalse(os.path.exists(dnf_calls[0][1]["XDG_STATE_HOME"]))  # removed afterwards
        self.assertEqual(data["without_repo"], ["example-package"])
        self.assertEqual(data["flatpak_apps"], [])

    def test_flatpak_query_failure_fails_the_group_instead_of_reporting_zero(self):
        def fake_run(*cmd, ok_codes=(0,), env_extra=None):
            if cmd[0] == "flatpak":
                raise RuntimeError("flatpak exited 1")
            return {"repolist": "h\n", "repoquery": "", "check-upgrade": "{}"}[cmd[1]]
        with mock.patch.object(machine, "_run", fake_run), \
             mock.patch.dict(machine.GROUPS, {k: (lambda: {}) for k in machine.GROUPS if k != "packages"}):
            items = machine.collect({})
        self.assertEqual(items["packages"]["kind"], "error")

    def test_home_sizes_and_broken_links(self):
        with tempfile.TemporaryDirectory() as root, \
             mock.patch.object(machine, "HOME_TOP_MIB", 5), mock.patch.object(machine, "HOME_CHILD_MIB", 5):
            os.makedirs(os.path.join(root, ".cache", "big"))
            with open(os.path.join(root, ".cache", "big", "f"), "wb") as f:
                f.write(b"\1" * (6 * 1024 * 1024))
            os.makedirs(os.path.join(root, ".local", "bin"))
            os.symlink("/nonexistent/tool", os.path.join(root, ".local", "bin", "gone"))
            data = machine.home(root)
        self.assertEqual(data["sizes_mib"], {".cache": 6, ".cache/big": 6})
        self.assertEqual(data["local_bin"], {"gone": "BROKEN -> /nonexistent/tool"})
        self.assertEqual(machine.attention({"kind": "home", "data": data}), ["Broken symlinks in ~/.local/bin: gone"])


if __name__ == "__main__":
    unittest.main()

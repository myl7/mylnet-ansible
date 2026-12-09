"""Render the Clash subscription template and assert both flavors.

The template is rendered with plain Jinja2 instead of Ansible's templar: the
Ansible-specific ``to_json`` and ``regex_replace`` filters and
``lookup('ansible.builtin.file', ...)`` call are stubbed with matching
behavior, so the test runs without inventories or secrets. ``clash_tailnet``
selects the flavor the same way the playbook's two render tasks do.
"""

import json
import re
import unittest
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from plugins.filter.proxy import move_first

TEMPLATE_PATH = Path(__file__).resolve().parents[1] / "playbooks" / "templates" / "proxy" / "clash.yaml.j2"

PROXY_HOSTNAMES = ["bwh", "jp1", "sg1"]
PROXY_HOSTS = {"bwh": "203.0.113.1", "jp1": "203.0.113.2", "sg1": "203.0.113.3"}
PROXY_PORTS = {"bwh": 8443, "jp1": 443, "sg1": 8443}
PROXY_TAILNET_IPS = {"bwh": "100.64.0.11", "jp1": "100.64.0.12", "sg1": "100.64.0.13"}
PROXY_VLESS_CREDENTIALS = {
    host: {"uuid": f"uuid-{host}", "reality_public_key": f"pub-{host}", "reality_short_id": f"sid-{host}"}
    for host in PROXY_HOSTNAMES
}
TAILNET_SOCKS = {
    "cu": {"host": "100.64.0.14", "port": 10800, "udp": False},
    "host": {"host": "100.64.0.15", "port": 10810, "udp": True},
}
PUBLIC_EGRESS = ["DIRECT", "bwh", "jp1", "sg1"]
TAILNET_EGRESS = [*PUBLIC_EGRESS, "bwh-ts", "jp1-ts", "sg1-ts", "cu-ts", "host-ts"]
APP_EGRESS = ["DIRECT", "default", "proxy", "ai", "cn", "hk"]
TAILNET_DOMAIN = "tailnet-d39d.ts.net"
TAILNET_HOSTNAME = "vs30-mihomo"

# The template drops the first line, matching secrets/clash_rules_extend.yaml
# whose leading `---` must not end up inside the rules list.
EXTEND_RULES = (
    "--- leading marker line\n"
    "  - DOMAIN-SUFFIX,extend.example,DIRECT\n"
    "  - DOMAIN,extend2.example,proxy"
)


def render_config(**extra_vars: Any) -> dict[str, Any]:
    env = Environment(
        loader=FileSystemLoader(TEMPLATE_PATH.parent),
        undefined=StrictUndefined,
        keep_trailing_newline=True,
    )
    env.filters["to_json"] = lambda value: json.dumps(value)
    env.filters["regex_replace"] = lambda value, pattern, replacement: re.sub(pattern, replacement, value)
    env.filters["move_first"] = move_first
    env.globals["lookup"] = lambda plugin, path: EXTEND_RULES

    variables: dict[str, Any] = {
        "proxy_hostnames": PROXY_HOSTNAMES,
        "proxy_hosts": PROXY_HOSTS,
        "proxy_ports": PROXY_PORTS,
        "proxy_tailnet_ips": PROXY_TAILNET_IPS,
        "proxy_vless_credentials": PROXY_VLESS_CREDENTIALS,
        "tailnet_socks": TAILNET_SOCKS,
        "proxy_ai_hostname": "jp1",
        "proxy_proxy_hostname": "jp1",
        "proxy_reality_server_name": "panel.myl.moe",
        "clash_tailnet_domain": TAILNET_DOMAIN,
        "clash_tailscale_hostname": TAILNET_HOSTNAME,
        "clash_tailnet": True,
    }
    variables.update(extra_vars)
    rendered = env.get_template(TEMPLATE_PATH.name).render(**variables)
    return yaml.safe_load(rendered)


class TailscaleOutboundTest(unittest.TestCase):
    config: dict[str, Any]

    @classmethod
    def setUpClass(cls):
        cls.config = render_config()

    def test_proxy_names(self):
        self.assertEqual(
            {p["name"] for p in self.config["proxies"]},
            set(PROXY_HOSTNAMES)
            | {f"{host}-ts" for host in PROXY_HOSTNAMES}
            | {"cu-ts", "host-ts", "TAILNET"},
        )

    def test_vless_proxies_unchanged(self):
        for proxy in self.config["proxies"][:3]:
            self.assertEqual(proxy["type"], "vless")
            self.assertEqual(proxy["udp"], True)
            self.assertEqual(proxy["packet-encoding"], "xudp")
            self.assertEqual(proxy["servername"], "panel.myl.moe")

    def test_tailnet_vless_variants(self):
        by_name = {p["name"]: p for p in self.config["proxies"]}
        for host in PROXY_HOSTNAMES:
            proxy = by_name[f"{host}-ts"]
            self.assertEqual(proxy["type"], "vless")
            self.assertEqual(proxy["server"], PROXY_TAILNET_IPS[host])
            self.assertEqual(proxy["port"], PROXY_PORTS[host])
            self.assertEqual(proxy["uuid"], PROXY_VLESS_CREDENTIALS[host]["uuid"])
            self.assertEqual(proxy["servername"], "panel.myl.moe")
            self.assertEqual(
                proxy["reality-opts"],
                {
                    "public-key": PROXY_VLESS_CREDENTIALS[host]["reality_public_key"],
                    "short-id": PROXY_VLESS_CREDENTIALS[host]["reality_short_id"],
                },
            )
            self.assertEqual(proxy["dialer-proxy"], "TAILNET")
        for host in PROXY_HOSTNAMES:
            public = by_name[host]
            self.assertEqual(public["server"], PROXY_HOSTS[host])
            self.assertNotIn("dialer-proxy", public)

    def test_tailnet_socks_outbounds(self):
        by_name = {proxy["name"]: proxy for proxy in self.config["proxies"]}
        for name, socks in TAILNET_SOCKS.items():
            self.assertEqual(
                by_name[f"{name}-ts"],
                {
                    "name": f"{name}-ts",
                    "type": "socks5",
                    "server": socks["host"],
                    "port": socks["port"],
                    "udp": socks["udp"],
                    "dialer-proxy": "TAILNET",
                },
            )

    def test_tailscale_outbound(self):
        by_name = {p["name"]: p for p in self.config["proxies"]}
        tailscale = by_name["TAILNET"]
        self.assertEqual(tailscale["type"], "tailscale")
        # The control plane dials through the underlay selector.
        self.assertEqual(tailscale["dialer-proxy"], "ts-underlay")
        # The identity must survive subscription refreshes and restarts.
        self.assertEqual(tailscale["state-dir"], "./tailscale")

    def test_tailscale_auth_key_injection(self):
        config = render_config(clash_tailscale_auth_key="tskey-auth-demo")
        by_name = {p["name"]: p for p in config["proxies"]}
        self.assertEqual(by_name["TAILNET"]["auth-key"], "tskey-auth-demo")

    def test_proxy_groups(self):
        self.assertEqual(
            [(group["name"], group["proxies"]) for group in self.config["proxy-groups"]],
            [
                ("default", TAILNET_EGRESS),
                ("proxy", ["jp1", "DIRECT", "bwh", "sg1", "bwh-ts", "jp1-ts", "sg1-ts", "cu-ts", "host-ts"]),
                ("ai", ["jp1", "DIRECT", "bwh", "sg1", "bwh-ts", "jp1-ts", "sg1-ts", "cu-ts", "host-ts"]),
                ("cn", TAILNET_EGRESS),
                ("hk", ["host-ts", *TAILNET_EGRESS[:-1]]),
                ("ts-underlay", PUBLIC_EGRESS),
                ("bochk", APP_EGRESS),
                ("米游社", ["proxy", "DIRECT", "default", "ai", "cn", "hk"]),
                ("UU 远程", ["hk", *APP_EGRESS[:-1]]),
            ],
        )

    def test_hk_defaults_to_direct_without_host_ts(self):
        config = render_config(tailnet_socks={"cu": TAILNET_SOCKS["cu"]})
        self.assertNotIn("host-ts", {proxy["name"] for proxy in config["proxies"]})
        hk = next(group for group in config["proxy-groups"] if group["name"] == "hk")
        self.assertEqual(hk["proxies"], TAILNET_EGRESS[:-1])

    def test_dns(self):
        dns = self.config["dns"]
        self.assertEqual(dns["nameserver-policy"], {f"+.{TAILNET_DOMAIN}": "ts://TAILNET"})
        # The global "*" filter keeps every hostname, tailnet names included,
        # on real IPs instead of fake IPs.
        self.assertIn("*", dns["fake-ip-filter"])

    def test_sniffer(self):
        sniffer = self.config["sniffer"]
        self.assertTrue(sniffer["enable"])
        # Outbounds dial the sniffed domain, never the client-resolved IP:
        # behind a poisoned resolver that IP is garbage.
        self.assertTrue(sniffer["override-destination"])

    def test_tailnet_rules_precede_private_rules(self):
        rules = self.config["rules"]
        tailnet_rules = [
            rule
            for rule in rules
            if rule.endswith((",TAILNET", ",TAILNET,no-resolve"))
        ]
        self.assertTrue(tailnet_rules, "no rule routes to TAILNET")
        first_private = min(
            rules.index(rule)
            for rule in ("GEOSITE,private,DIRECT", "GEOIP,private,DIRECT,no-resolve")
            if rule in rules
        )
        for rule in tailnet_rules:
            self.assertLess(rules.index(rule), first_private, rule)
        # The broad ts.net DIRECT rule stays, behind the specific tailnet rule.
        self.assertIn("DOMAIN-SUFFIX,ts.net,DIRECT", rules)
        self.assertLess(
            rules.index(f"DOMAIN-SUFFIX,{TAILNET_DOMAIN},TAILNET"),
            rules.index("DOMAIN-SUFFIX,ts.net,DIRECT"),
        )

    def test_existing_and_extend_rules_preserved(self):
        rules = self.config["rules"]
        # The extend file's rules land in the rules list; its leading `---`
        # marker must not (it would break rule parsing).
        self.assertIn("DOMAIN-SUFFIX,extend.example,DIRECT", rules)
        self.assertIn("DOMAIN,extend2.example,proxy", rules)
        self.assertIn("GEOIP,private,DIRECT,no-resolve", rules)
        self.assertIn("DOMAIN-SUFFIX,ts.net,DIRECT", rules)
        self.assertIn("DOMAIN,downloads.claude.ai,DIRECT", rules)
        self.assertEqual(rules[-1], "MATCH,DIRECT")

    def test_ai_rules(self):
        rules = self.config["rules"]
        ai_rules = [rule for rule in rules if rule.rsplit(",", 1)[-1] == "ai"]
        domain_ai = [rule for rule in ai_rules if rule.startswith("DOMAIN")]
        asn_ai = [rule for rule in ai_rules if rule.startswith("IP-ASN")]
        # Both routing dimensions exist: domain-based and ASN-based.
        self.assertTrue(domain_ai)
        self.assertTrue(asn_ai)
        # Every AI rule stays ahead of the final match. The domain rules
        # also precede the first CN capture; the ASN catch-alls deliberately
        # sit between GEOSITE,cn and GEOIP,CN (domain match is the precise
        # signal, ASN ranges only catch leftover egress IPs).
        for ai_rule in ai_rules:
            self.assertLess(rules.index(ai_rule), rules.index("MATCH,DIRECT"))
        for ai_rule in domain_ai:
            self.assertLess(rules.index(ai_rule), rules.index("GEOSITE,cn,cn"))
        for ai_rule in asn_ai:
            self.assertLess(rules.index("GEOSITE,cn,cn"), rules.index(ai_rule))
            self.assertLess(rules.index(ai_rule), rules.index("GEOIP,CN,cn"))


class PlainFlavorTest(unittest.TestCase):
    """clash_tailnet: false — the plain subscription for clients with native
    tailscale or none: no TAILNET outbound, no tailnet nodes, groups, DNS
    policy, or rules."""

    config: dict[str, Any]

    @classmethod
    def setUpClass(cls):
        cls.config = render_config(clash_tailnet=False)

    def test_proxy_names(self):
        self.assertEqual(
            {p["name"] for p in self.config["proxies"]}, set(PROXY_HOSTNAMES)
        )

    def test_no_tailnet_outbound_or_dialers(self):
        for proxy in self.config["proxies"]:
            self.assertNotIn("dialer-proxy", proxy)
        self.assertNotIn("TAILNET", [p["name"] for p in self.config["proxies"]])

    def test_proxy_groups(self):
        self.assertEqual(
            [(group["name"], group["proxies"]) for group in self.config["proxy-groups"]],
            [
                ("default", PUBLIC_EGRESS),
                ("proxy", ["jp1", "DIRECT", "bwh", "sg1"]),
                ("ai", ["jp1", "DIRECT", "bwh", "sg1"]),
                ("cn", PUBLIC_EGRESS),
                ("hk", PUBLIC_EGRESS),
                ("bochk", APP_EGRESS),
                ("米游社", ["proxy", "DIRECT", "default", "ai", "cn", "hk"]),
                ("UU 远程", ["hk", *APP_EGRESS[:-1]]),
            ],
        )

    def test_dns(self):
        dns = self.config["dns"]
        # No ts://TAILNET policy; real-IP resolution for tailnet names stays.
        self.assertNotIn("nameserver-policy", dns)
        self.assertIn("*", dns["fake-ip-filter"])
        self.assertIn("*.ts.net", dns["fake-ip-filter"])

    def test_sniffer(self):
        sniffer = self.config["sniffer"]
        self.assertTrue(sniffer["enable"])
        # Outbounds dial the sniffed domain, never the client-resolved IP:
        # behind a poisoned resolver that IP is garbage.
        self.assertTrue(sniffer["override-destination"])

    def test_rules(self):
        rules = self.config["rules"]
        # The tailnet range is no longer routed to an outbound; it falls
        # through to the private rules.
        self.assertFalse(any("TAILNET" in rule for rule in rules))
        self.assertIn("GEOSITE,private,DIRECT", rules)
        self.assertIn("DOMAIN-SUFFIX,ts.net,DIRECT", rules)
        self.assertIn("DOMAIN,downloads.claude.ai,DIRECT", rules)
        self.assertIn("GEOSITE,cn,cn", rules)
        self.assertIn("GEOIP,CN,cn", rules)
        self.assertEqual(rules[-1], "MATCH,DIRECT")

    def test_uu_rules_sit_between_private_and_cn_rules(self):
        for config in (self.config, render_config()):
            rules = config["rules"]
            uu_rules = [rule for rule in rules if rule.endswith(",UU 远程")]
            self.assertIn(r"PROCESS-PATH-REGEX,/UURemote\.app/Contents/,UU 远程", uu_rules)
            self.assertIn("PROCESS-NAME,com.netease.uuremote,UU 远程", uu_rules)
            self.assertIn("DOMAIN-SUFFIX,nrd.nie.163.com,UU 远程", uu_rules)
            for rule in uu_rules:
                self.assertGreater(rules.index(rule), rules.index("DOMAIN-SUFFIX,ts.net,DIRECT"))
                self.assertLess(rules.index(rule), rules.index("GEOSITE,cn,cn"))

    def test_rules_editor_targets_exist_in_both_flavors(self):
        compose = TEMPLATE_PATH.parent.parent / "mylnet-proxy-rules" / "compose.yaml.j2"
        environment = yaml.safe_load(compose.read_text())["services"]["mylnet-proxy-rules"]["environment"]
        targets = next(entry for entry in environment if entry.startswith("MYLNET_TARGETS="))
        plain_groups = {group["name"] for group in self.config["proxy-groups"]}
        tailnet_groups = {group["name"] for group in render_config()["proxy-groups"]}
        self.assertEqual(
            set(targets.split("=", 1)[1].split(",")),
            (plain_groups & tailnet_groups) | {"DIRECT", "REJECT", "REJECT-DROP", "PASS"},
        )


if __name__ == "__main__":
    unittest.main()

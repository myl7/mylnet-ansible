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
from typing import TYPE_CHECKING, Any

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
EGRESS_GROUP_DEFAULTS = {"default": "DIRECT", "proxy": "jp1", "ai": "jp1", "cn": "DIRECT"}
APP_GROUP_DEFAULTS = {"bochk": "DIRECT", "米游社": "proxy"}
APP_EGRESS = ["DIRECT", *EGRESS_GROUP_DEFAULTS]
BUILTIN_TARGETS = {"DIRECT", "REJECT", "REJECT-DROP", "PASS"}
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


def rule_target(rule: str) -> str:
    fields = rule.split(",")
    return fields[1] if fields[0] == "MATCH" else fields[2]


def fake_ip_filtered(name: str, patterns: list[str]) -> bool:
    """Match like mihomo domain wildcards in blacklist mode.

    https://wiki.metacubex.one/en/handbook/syntax/#domain-wildcards: ``*``
    matches exactly one label, ``+.`` matches the suffix and the domain
    itself, ``.`` matches the suffix only.
    """
    labels = name.split(".")
    for pattern in patterns:
        if pattern.startswith("+."):
            suffix = pattern[2:]
            if name == suffix or name.endswith("." + suffix):
                return True
        elif pattern.startswith("."):
            if name.endswith(pattern):
                return True
        else:
            parts = pattern.split(".")
            if len(parts) == len(labels) and all(p in ("*", l) for p, l in zip(parts, labels)):
                return True
    return False


# The contract is a mixin so unittest does not run it without a flavor, but
# mypy still needs to see the TestCase assertions on it.
if TYPE_CHECKING:
    ContractBase = unittest.TestCase
else:
    ContractBase = object


class RoutingContract(ContractBase):
    """Behavior both flavors share, written from the intended routing."""

    config: dict[str, Any]
    egress: list[str]

    def groups(self) -> dict[str, list[str]]:
        return {group["name"]: group["proxies"] for group in self.config["proxy-groups"]}

    def test_unmatched_traffic_uses_default_group(self):
        self.assertEqual(self.config["rules"][-1], "MATCH,default")

    def test_claude_downloads_use_general_ai_rule(self):
        rules = [rule.split(",") for rule in self.config["rules"]]
        self.assertIn(["DOMAIN-KEYWORD", "claude", "ai"], rules)
        for domain in ("download.claude.ai", "downloads.claude.ai"):
            self.assertFalse(any(rule[1] == domain for rule in rules), domain)

    def test_every_rule_target_exists(self):
        known = set(self.groups()) | {proxy["name"] for proxy in self.config["proxies"]} | BUILTIN_TARGETS
        for rule in self.config["rules"]:
            self.assertIn(rule_target(rule), known, rule)

    def test_every_group_is_used_directly(self):
        # Being listed as an option inside another group does not count: a
        # group only routes traffic when a rule or a dialer-proxy names it.
        used = {rule_target(rule) for rule in self.config["rules"]}
        used |= {proxy["dialer-proxy"] for proxy in self.config["proxies"] if "dialer-proxy" in proxy}
        self.assertEqual(set(self.groups()) - used, set())

    def test_group_defaults(self):
        groups = self.groups()
        for name, default in {**EGRESS_GROUP_DEFAULTS, **APP_GROUP_DEFAULTS}.items():
            self.assertEqual(groups[name][0], default, name)

    def test_egress_groups_offer_every_egress(self):
        groups = self.groups()
        for name in EGRESS_GROUP_DEFAULTS:
            self.assertCountEqual(groups[name], self.egress, name)

    def test_app_groups_offer_egress_groups(self):
        groups = self.groups()
        for name in APP_GROUP_DEFAULTS:
            self.assertCountEqual(groups[name], APP_EGRESS, name)

    def test_no_uu_remote(self):
        self.assertFalse([name for name in self.groups() if "UU" in name])
        removed = ("uuremote", "uuyc", "nrd.nie.163.com")
        self.assertFalse([rule for rule in self.config["rules"] if any(m in rule.lower() for m in removed)])

    def test_tailnet_names_skip_fake_ip(self):
        patterns = self.config["dns"]["fake-ip-filter"]
        self.assertTrue(fake_ip_filtered(f"cu.{TAILNET_DOMAIN}", patterns))
        self.assertTrue(fake_ip_filtered("localhost", patterns))
        self.assertFalse(fake_ip_filtered("example.org", patterns))

    def test_no_dead_dns_fallback_filter(self):
        dns = self.config["dns"]
        self.assertTrue(dns.get("fallback") or "fallback-filter" not in dns)


class TailscaleOutboundTest(RoutingContract, unittest.TestCase):
    egress = TAILNET_EGRESS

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

    def test_dns(self):
        dns = self.config["dns"]
        self.assertEqual(dns["nameserver-policy"], {f"+.{TAILNET_DOMAIN}": "ts://TAILNET"})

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
            self.assertLess(rules.index(ai_rule), len(rules) - 1)
        for ai_rule in domain_ai:
            self.assertLess(rules.index(ai_rule), rules.index("GEOSITE,cn,cn"))
        for ai_rule in asn_ai:
            self.assertLess(rules.index("GEOSITE,cn,cn"), rules.index(ai_rule))
            self.assertLess(rules.index(ai_rule), rules.index("GEOIP,CN,cn"))


class PlainFlavorTest(RoutingContract, unittest.TestCase):
    """clash_tailnet: false — the plain subscription for clients with native
    tailscale or none: no TAILNET outbound, no tailnet nodes, groups, DNS
    policy, or rules."""

    egress = PUBLIC_EGRESS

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

    def test_dns(self):
        dns = self.config["dns"]
        # No ts://TAILNET policy; real-IP resolution for tailnet names stays.
        self.assertNotIn("nameserver-policy", dns)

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
        self.assertIn("GEOSITE,cn,cn", rules)
        self.assertIn("GEOIP,CN,cn", rules)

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

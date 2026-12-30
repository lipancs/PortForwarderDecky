from __future__ import annotations

import unittest
from pathlib import Path

from rinetd_manager import (
    RuleError,
    normalize_rule,
    render_config,
    validate_rule_set,
)


class RuleNormalizationTests(unittest.TestCase):
    def test_tcp_rule_is_canonicalized(self) -> None:
        rule = normalize_rule(
            {
                "name": "  My   service ",
                "protocol": "TCP",
                "bind_address": "0.0.0.0",
                "bind_port": "8080",
                "connect_address": "192.168.1.10",
                "connect_port": 80,
                "enabled": True,
            }
        )
        self.assertEqual(rule["name"], "My service")
        self.assertEqual(rule["protocol"], "tcp")
        self.assertEqual(rule["bind_port"], 8080)
        self.assertEqual(rule["connect_port"], 80)
        self.assertEqual(rule["timeout"], 72)
        self.assertRegex(rule["id"], r"^[a-f0-9]{32}$")

    def test_udp_rule_keeps_timeout_and_ipv6(self) -> None:
        rule = normalize_rule(
            {
                "protocol": "udp",
                "bind_address": "::1",
                "bind_port": 5353,
                "connect_address": "2001:db8::10",
                "connect_port": 53,
                "timeout": "30",
            }
        )
        self.assertEqual(rule["timeout"], 30)
        self.assertEqual(rule["bind_address"], "::1")
        self.assertEqual(rule["connect_address"], "2001:db8::10")
        self.assertEqual(rule["name"], "UDP 5353")

    def test_invalid_rule_inputs_are_rejected(self) -> None:
        valid = {
            "protocol": "tcp",
            "bind_address": "127.0.0.1",
            "bind_port": 8080,
            "connect_address": "127.0.0.1",
            "connect_port": 80,
        }
        invalid_patches = [
            {"connect_address": "example.com"},
            {"bind_address": "localhost"},
            {"bind_port": 0},
            {"bind_port": 65536},
            {"bind_port": True},
            {"bind_port": "abc"},
            {"connect_port": -1},
            {"protocol": "icmp"},
            {"enabled": "yes"},
            {"name": "x" * 65},
            {"timeout": 0, "protocol": "udp"},
            {"timeout": 86401, "protocol": "udp"},
            {"connect_address": "fe80::1%eth0"},
        ]
        for patch in invalid_patches:
            with self.subTest(patch=patch):
                payload = dict(valid)
                payload.update(patch)
                with self.assertRaises(RuleError):
                    normalize_rule(payload)

    def test_conflicting_listeners_are_rejected(self) -> None:
        first = normalize_rule(
            {
                "id": "rule-one-1234",
                "name": "one",
                "protocol": "tcp",
                "bind_address": "0.0.0.0",
                "bind_port": 8080,
                "connect_address": "127.0.0.1",
                "connect_port": 80,
            }
        )
        second = normalize_rule(
            {
                "id": "rule-two-1234",
                "name": "two",
                "protocol": "tcp",
                "bind_address": "127.0.0.1",
                "bind_port": 8080,
                "connect_address": "127.0.0.1",
                "connect_port": 81,
            }
        )
        with self.assertRaises(RuleError):
            validate_rule_set([first, second])

    def test_different_addresses_or_protocols_do_not_conflict(self) -> None:
        rules = [
            normalize_rule(
                {
                    "id": "rule-one-1234",
                    "protocol": "tcp",
                    "bind_address": "127.0.0.1",
                    "bind_port": 8080,
                    "connect_address": "127.0.0.1",
                    "connect_port": 80,
                }
            ),
            normalize_rule(
                {
                    "id": "rule-two-1234",
                    "protocol": "tcp",
                    "bind_address": "127.0.0.2",
                    "bind_port": 8080,
                    "connect_address": "127.0.0.1",
                    "connect_port": 80,
                }
            ),
            normalize_rule(
                {
                    "id": "rule-three-1234",
                    "protocol": "udp",
                    "bind_address": "127.0.0.1",
                    "bind_port": 8080,
                    "connect_address": "127.0.0.1",
                    "connect_port": 80,
                }
            ),
        ]
        validate_rule_set(rules)

    def test_ipv6_wildcard_conflicts_with_ipv4_listener_on_same_port(self) -> None:
        rules = [
            normalize_rule(
                {
                    "id": "rule-v6-1234",
                    "protocol": "tcp",
                    "bind_address": "::",
                    "bind_port": 8080,
                    "connect_address": "::1",
                    "connect_port": 80,
                }
            ),
            normalize_rule(
                {
                    "id": "rule-v4-1234",
                    "protocol": "tcp",
                    "bind_address": "127.0.0.1",
                    "bind_port": 8080,
                    "connect_address": "127.0.0.1",
                    "connect_port": 80,
                }
            ),
        ]
        with self.assertRaises(RuleError):
            validate_rule_set(rules)

    def test_disabled_rule_does_not_hold_port(self) -> None:
        first = normalize_rule(
            {
                "id": "rule-one-1234",
                "protocol": "tcp",
                "bind_address": "0.0.0.0",
                "bind_port": 8080,
                "connect_address": "127.0.0.1",
                "connect_port": 80,
                "enabled": False,
            }
        )
        second = normalize_rule(
            {
                "id": "rule-two-1234",
                "protocol": "tcp",
                "bind_address": "0.0.0.0",
                "bind_port": 8080,
                "connect_address": "127.0.0.1",
                "connect_port": 81,
            }
        )
        validate_rule_set([first, second])

    def test_rendered_config_uses_protocol_suffix_and_options(self) -> None:
        tcp_rule = normalize_rule(
            {
                "name": "web",
                "protocol": "tcp",
                "bind_address": "0.0.0.0",
                "bind_port": 8080,
                "connect_address": "192.168.1.10",
                "connect_port": 80,
            }
        )
        udp_rule = normalize_rule(
            {
                "name": "dns",
                "protocol": "udp",
                "bind_address": "::1",
                "bind_port": 5353,
                "connect_address": "2001:db8::10",
                "connect_port": 53,
                "timeout": 15,
            }
        )
        disabled_rule = normalize_rule(
            {
                "name": "off",
                "protocol": "tcp",
                "bind_address": "127.0.0.1",
                "bind_port": 9999,
                "connect_address": "127.0.0.1",
                "connect_port": 9999,
                "enabled": False,
            }
        )
        config = render_config(
            [tcp_rule, udp_rule, disabled_rule],
            Path("/tmp/with space/rinetd.log"),
            Path("/tmp/with space/rinetd.pid"),
        )
        self.assertIn('logfile "/tmp/with space/rinetd.log"', config)
        self.assertIn('pidlogfile "/tmp/with space/rinetd.pid"', config)
        self.assertIn("0.0.0.0 8080/tcp 192.168.1.10 80/tcp", config)
        self.assertIn("::1 5353/udp 2001:db8::10 53/udp [timeout=15]", config)
        self.assertNotIn("9999", config)
        self.assertIn("# web", config)
        self.assertIn("# dns", config)

    def test_rendered_config_strips_control_characters_from_comments(self) -> None:
        rule = normalize_rule(
            {
                "name": "good\n#bad",
                "protocol": "tcp",
                "bind_address": "127.0.0.1",
                "bind_port": 8080,
                "connect_address": "127.0.0.1",
                "connect_port": 80,
            }
        )
        config = render_config(
            [rule],
            Path("/tmp/rinetd.log"),
            Path("/tmp/rinetd.pid"),
        )
        self.assertEqual(config.count("\n# good #bad\n"), 1)


if __name__ == "__main__":
    unittest.main()

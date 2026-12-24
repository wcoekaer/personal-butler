"""Is somebody pretending to be you? (identity.py)"""
import datetime as dt
import unittest
from unittest import mock

import identity

NOW = dt.datetime(2026, 3, 5, 12, tzinfo=dt.timezone.utc).timestamp()


class Guard(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.time, self.events = NOW, []
        self.certs = [{"id": "1", "dns_names": ["example.org"], "issuer": {"friendly_name": "Good CA"}}]
        self.dns = {("example.org", "NS"): ["ns1.host.example."], ("example.org", "A"): ["192.0.2.1"], ("example.org", "TXT"): ['"v=spf1 -all"', '"other"']}
        self.rdap = {"events": [{"eventAction": "expiration", "eventDate": "2027-03-05T12:00:00Z"}], "status": ["client transfer prohibited"],
                     "entities": [{"roles": ["registrar"], "vcardArray": ["vcard", [["fn", {}, "text", "Good Registrar"]]]}]}
        self.down = set()
        with mock.patch.object(identity.feeds.Feed, "__init__", self.plain):
            self.guard = identity.IdentityGuard({"domains": ["example.org"]}, None)
        self.guard.clock = lambda: self.time
        self.guard.emit = self.events.append
        self.guard.get_json = self.get_json

    @staticmethod
    def plain(self, cfg, home):
        self.cfg, self.state = cfg, {}

    async def get_json(self, session, url, params=None, **more):
        params = dict(params or {})
        if "certspotter" in url:
            if "certs" in self.down:
                raise RuntimeError("HTTP 429")
            return [c for c in self.certs if int(c["id"]) > int(params.get("after") or 0)]
        if "rdap" in url:
            if "rdap" in self.down:
                raise RuntimeError("HTTP 500")
            return self.rdap
        if "dns" in self.down:
            return {"Status": 2}
        rows, kinds = self.dns.get((params["name"], params["type"])), {"A": 1, "NS": 2, "MX": 15, "TXT": 16, "AAAA": 28, "CAA": 257}
        return {"Status": 0 if rows else 3, "Answer": [{"type": kinds[params["type"]], "data": x} for x in rows or []]}

    async def look(self, times=1, after=3600):
        for _ in range(times):
            await self.guard.poll(None)
            self.time += after
        told, self.events[:] = [(e["kind"], e["detail"]) for e in self.events], []
        return told

    async def test_the_first_look_only_learns(self):
        self.dns[("examp1e.org", "NS")] = ["ns.old.example"]
        self.assertEqual(await self.look(3), [])

    async def test_a_certificate_from_a_stranger(self):
        await self.look()
        self.time += 86400
        self.certs.append({"id": "2", "dns_names": ["example.org", "unrelated.example"], "issuer": {"friendly_name": "Odd CA"}})
        self.certs.append({"id": "3", "dns_names": ["login.example.org"], "issuer": {"friendly_name": "Good CA"}})
        self.certs.append({"id": "4", "dns_names": ["example.org"], "issuer": {"friendly_name": "Good CA"}})
        told = await self.look()
        self.assertEqual([k for k, _ in told], ["identity_certificate"] * 2)
        self.assertIn("Odd CA issued a certificate for example.org", told[0][1])
        self.assertIn("login.example.org", told[1][1])
        self.assertEqual(await self.look(3, 86400), [])

    async def test_a_changed_name_server_counts_when_it_stays(self):
        await self.look()
        self.dns[("example.org", "NS")] = ["ns.evil.example."]
        self.assertEqual(await self.look(), [])
        told = await self.look()
        self.assertEqual(told, [("identity_dns", "The name servers of example.org changed to ns.evil.example.")])
        self.assertEqual(await self.look(3), [])

    async def test_a_blink_is_not_a_change(self):
        await self.look()
        good = self.dns.pop(("example.org", "NS"))
        await self.look()
        self.dns[("example.org", "NS")] = good
        self.assertEqual(await self.look(3), [])
        self.down.add("dns")
        self.assertEqual(await self.look(3), [])

    async def test_a_host_that_moves(self):
        await self.look()
        self.dns[("example.org", "A")] = ["192.0.2.200"]                     # the same neighborhood
        self.assertEqual(await self.look(2), [])
        self.dns[("example.org", "A")] = ["198.51.100.7"]
        self.assertEqual(await self.look(2), [("identity_dns", "example.org points to a network it never pointed to before.")])
        self.dns[("example.org", "A")] = ["192.0.2.1"]                       # back to one it knows
        self.assertEqual(await self.look(2), [])

    async def test_mail_protection_that_disappears(self):
        await self.look()
        self.dns[("example.org", "TXT")] = ['"other"']
        self.assertEqual(await self.look(2), [("identity_dns", "The SPF record of example.org changed and is missing now.")])

    async def test_a_new_lookalike(self):
        await self.look()
        self.dns[("examp1e.org", "NS")] = ["ns.evil.example"]
        self.dns[("examp1e.org", "MX")] = ["10 mail.evil.example"]
        self.time += 86400
        self.assertEqual(await self.look(), [("identity_lookalike", "Somebody registered examp1e.org, which looks like your example.org and can receive mail.")])
        self.assertEqual(await self.look(2, 86400), [])

    async def test_the_registration(self):
        await self.look()
        self.rdap["status"] = ["active"]
        self.rdap["entities"][0]["vcardArray"][1][0][3] = "Odd Registrar"
        told = await self.look(1, 86400) + await self.look(1, 86400)
        self.assertEqual([d for _, d in told], ["example.org moved from Good Registrar to Odd Registrar.",
                                                "The transfer lock of example.org is gone, so it could be moved away from you."])

    async def test_it_warns_before_the_registration_runs_out_at_30_and_7_days(self):
        self.rdap["events"][0]["eventDate"] = "2026-04-10T12:00:00Z"            # 36 days
        told = [d for _, d in await self.look(36, 86400)]
        self.assertEqual(told, ["The registration of example.org runs out in 30 days.", "The registration of example.org runs out in 7 days."])

    async def test_one_service_down_does_not_stop_the_others(self):
        self.down |= {"certs", "rdap"}
        await self.look()
        self.dns[("example.org", "NS")] = ["ns.evil.example."]
        self.assertEqual(len(await self.look(2)), 1)

    async def test_no_address_leaves_without_a_key_and_a_yes(self):
        session = mock.Mock()
        with mock.patch.dict("os.environ", {"HIBP_API_KEY": "k"}):
            await self.guard.breaches(session)
        self.guard.emails = ["somebody@example.org"]
        with mock.patch.dict("os.environ", clear=True):
            await self.guard.breaches(session)
        session.get.assert_not_called()


class Names(unittest.TestCase):
    def test_one_slip_away(self):
        names = identity.lookalikes("example.org")
        for n in ("examp1e.org", "exarnple.org", "exmple.org", "exampple.org", "exmaple.org", "example.com"):
            self.assertIn(n, names)
        self.assertNotIn("example.org", names)
        self.assertTrue(all(n.count(".") == 1 and not n.startswith("-") for n in names))
        self.assertLess(len(names), 80)


if __name__ == "__main__":
    unittest.main()

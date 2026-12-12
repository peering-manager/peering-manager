from io import StringIO
from unittest.mock import patch

from django.core.management import CommandError, call_command
from django.test import TestCase

from bgp.models import Relationship
from devices.enums import DeviceStatus
from devices.models import Platform, Router
from net.models import Connection, PrefixListEntry

from ..functions import UnresolvableIRRObjectError
from ..management.commands import fix_direct_sessions_net
from ..models import AutonomousSystem, DirectPeeringSession, InternetExchange


def run(name, *args, **options):
    # `no_color` because Django colours by the process's real stdout, not by the stream given here
    out, err = StringIO(), StringIO()
    call_command(name, *args, stdout=out, stderr=err, no_color=True, **options)
    return out.getvalue(), err.getvalue()


class FixDirectSessionsNetTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.local_as = AutonomousSystem.objects.create(asn=64500, name="Local", affiliated=True)
        cls.remote_as = AutonomousSystem.objects.create(asn=64510, name="Remote")
        cls.relationship = Relationship.objects.create(name="Test", slug="test")

    def session(self, ip, local_ip, **kwargs):
        return DirectPeeringSession.objects.create(
            local_autonomous_system=self.local_as,
            autonomous_system=self.remote_as,
            relationship=self.relationship,
            ip_address=ip,
            local_ip_address=local_ip,
            **kwargs,
        )

    def addresses(self, session):
        session.refresh_from_db()
        return str(session.local_ip_address), str(session.ip_address)

    def test_widens_prefix_length_of_selected_sessions_only(self):
        no_local = self.session("198.51.100.5/30", None)
        self.assertEqual(("", ""), run("fix_direct_sessions_net"), "nothing to do without a local IP address")

        wrong = self.session("192.0.2.5/30", "192.0.2.1/30")
        v6 = self.session("2001:db8::5/126", "2001:db8::1/126")
        fine = self.session("192.0.2.130/30", "192.0.2.129/30")

        out, _ = run("fix_direct_sessions_net")

        self.assertEqual(("192.0.2.1/29", "192.0.2.5/29"), self.addresses(wrong))
        self.assertEqual(("2001:db8::1/125", "2001:db8::5/125"), self.addresses(v6))
        self.assertEqual(("192.0.2.129/30", "192.0.2.130/30"), self.addresses(fine))
        no_local.refresh_from_db()
        self.assertIsNone(no_local.local_ip_address)
        self.assertEqual("198.51.100.5/30", str(no_local.ip_address))
        self.assertIn("  - Found network 192.0.2.0/29", out)
        self.assertIn("  - Local IP 192.0.2.1/30 changed to 192.0.2.1/29", out)
        self.assertIn("  - Remote IP 192.0.2.5/30 changed to 192.0.2.5/29", out)
        self.assertIn("  - Session saved", out)
        self.assertEqual(1, out.count("Session does not need to be fixed"))
        self.assertEqual(3, out.count("[x] Found sessions"))

    def test_dry_run_prints_changes_without_saving(self):
        wrong = self.session("192.0.2.5/30", "192.0.2.1/30")

        out, _ = run("fix_direct_sessions_net", dry_run=True)

        self.assertEqual(("192.0.2.1/30", "192.0.2.5/30"), self.addresses(wrong))
        self.assertIn("changed to 192.0.2.1/29", out)
        self.assertNotIn("Session saved", out)

    def test_no_common_network_does_not_stop_other_sessions(self):
        unrelated = self.session("192.0.2.5/30", "10.0.0.1/30")
        other = self.session("192.0.2.133/30", "192.0.2.129/30")
        real_get_subnet = fix_direct_sessions_net.get_subnet

        # These addresses share only the /0, which `get_subnet` never tries before it raises. That is
        # an accident of its loop, so the error is forced here rather than relied on.
        def get_subnet(a, b):
            if str(a.ip) == "10.0.0.1":
                raise fix_direct_sessions_net.OutOfAddressSpaceError
            return real_get_subnet(a, b)

        with patch.object(fix_direct_sessions_net, "get_subnet", get_subnet):
            out, _ = run("fix_direct_sessions_net")

        self.assertEqual(("10.0.0.1/30", "192.0.2.5/30"), self.addresses(unrelated))
        self.assertEqual(("192.0.2.129/29", "192.0.2.133/29"), self.addresses(other))
        self.assertEqual(1, out.count("  - Error finding out network"))

    def test_mixed_address_families_do_not_stop_other_sessions(self):
        # Sessions are ordered by remote address, so `other` is processed after `mixed`
        mixed = self.session("2001:db8::5/126", "192.0.2.1/30")
        other = self.session("2001:db8::1:5/126", "2001:db8::1:1/126")

        out, _ = run("fix_direct_sessions_net")

        self.assertEqual(("192.0.2.1/30", "2001:db8::5/126"), self.addresses(mixed))
        self.assertEqual(("2001:db8::1:1/125", "2001:db8::1:5/125"), self.addresses(other))
        self.assertEqual(1, out.count("  - Error finding out network"))
        self.assertLess(out.index("Error finding out network"), out.index("Session saved"))

    def test_multihop_sessions_are_left_alone(self):
        # Loopback peering: multihop sessions may span networks
        multihop = self.session("198.51.100.1/32", "192.0.2.1/32", multihop_ttl=2)
        single_hop = self.session("192.0.2.133/30", "192.0.2.129/30")

        out, _ = run("fix_direct_sessions_net")

        self.assertEqual(("192.0.2.1/32", "198.51.100.1/32"), self.addresses(multihop))
        self.assertEqual(("192.0.2.129/29", "192.0.2.133/29"), self.addresses(single_hop))
        self.assertEqual(1, out.count("  - Multihop session does not need to be fixed"))

    def test_save_error_does_not_stop_other_sessions(self):
        first = self.session("192.0.2.5/30", "192.0.2.1/30")
        second = self.session("192.0.2.133/30", "192.0.2.129/30")
        real_save = DirectPeeringSession.save

        def save(session, *args, **kwargs):
            if session.pk == first.pk:
                raise RuntimeError("boom")
            return real_save(session, *args, **kwargs)

        with patch.object(DirectPeeringSession, "save", save):
            out, _ = run("fix_direct_sessions_net")

        self.assertEqual("192.0.2.1/30", self.addresses(first)[0])
        self.assertEqual("192.0.2.129/29", self.addresses(second)[0])
        self.assertEqual(1, out.count("Error saving session"))


class ImportAllIxSessionsTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.local_as = AutonomousSystem.objects.create(asn=64500, name="Local", affiliated=True)
        platform = Platform.objects.get(name="Juniper Junos")

        def router(name, **kwargs):
            return Router.objects.create(
                local_autonomous_system=cls.local_as, name=name, hostname=f"{name}.example.com", **kwargs
            )

        def ixp(name):
            return InternetExchange.objects.create(local_autonomous_system=cls.local_as, name=name, slug=name)

        cls.good_router = router("good", platform=platform)
        cls.ixp_ok, cls.ixp_empty, cls.ixp_unusable = ixp("ok"), ixp("empty"), ixp("unusable")
        cls.conn_ok = Connection.objects.create(internet_exchange_point=cls.ixp_ok, router=cls.good_router)
        cls.conn_other = Connection.objects.create(internet_exchange_point=cls.ixp_ok, router=cls.good_router)
        for kwargs in (
            {"router": None},
            {"router": router("disabled", platform=platform, status=DeviceStatus.DISABLED)},
            {"router": router("noplatform", platform=None)},
        ):
            Connection.objects.create(internet_exchange_point=cls.ixp_unusable, **kwargs)

    def test_imports_only_connections_with_usable_routers(self):
        with patch("peering.models.InternetExchange.import_sessions", return_value=(3, 2)) as imp:
            out, _ = run("import_all_ix_sessions")

        self.assertEqual({self.conn_ok, self.conn_other}, {c.args[0] for c in imp.call_args_list})
        self.assertEqual(2, imp.call_count)
        self.assertEqual(
            "[*] Importing existing sessions from IXPs\n" + "[*] Imported 3 sessions for 2 autonomous systems\n" * 2,
            out,
        )

    def test_nothing_to_do_without_ixps(self):
        InternetExchange.objects.all().delete()
        with patch("peering.models.InternetExchange.import_sessions") as imp:
            out, _ = run("import_all_ix_sessions")
        imp.assert_not_called()
        self.assertEqual("[*] Importing existing sessions from IXPs\n", out)

    def test_verbosity_2_explains_skipped_objects(self):
        with patch("peering.models.InternetExchange.import_sessions", return_value=(0, 0)):
            out, _ = run("import_all_ix_sessions", verbosity=2)

        self.assertIn("[*] Attempting to import sessions for ok", out)
        self.assertIn("  - No connections on empty", out)
        self.assertEqual(3, out.count("no router associated or router is not usable"))


def prefixes(v6=(), v4=()):
    return {
        "ipv6": [{"prefix": p, "exact": True} for p in v6],
        "ipv4": [{"prefix": p, "exact": True} for p in v4],
    }


class IrrCommandTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a1 = AutonomousSystem.objects.create(asn=65001, name="One", irr_as_set="AS-ONE")
        cls.a2 = AutonomousSystem.objects.create(asn=65002, name="Two", irr_as_set="AS-TWO")
        cls.a3 = AutonomousSystem.objects.create(asn=65003, name="Three", irr_as_set="AS-THREE")

    def setUp(self):
        self.data = {
            65001: prefixes(["2001:db8:1::/48"], ["192.0.2.0/24", "198.51.100.0/24"]),
            65002: prefixes(["2001:db8:2::/48"], ["203.0.113.0/24"]),
            65003: prefixes(["2001:db8:3::/48"]),
        }
        patcher = patch("peering.services.irr.BgpqPrefixSource.retrieve", side_effect=lambda a_s: self.data[a_s.asn])
        self.retrieve = patcher.start()
        self.addCleanup(patcher.stop)
        # The real lookup always includes the AS's own number
        patcher = patch(
            "peering.models.AutonomousSystem.retrieve_irr_as_set_as_list",
            autospec=True,
            side_effect=lambda a_s: [a_s.asn, 65099],
        )
        self.as_list = patcher.start()
        self.addCleanup(patcher.stop)

    def fresh(self, a_s):
        return AutonomousSystem.objects.get(pk=a_s.pk)

    def stored(self, a_s):
        a_s = self.fresh(a_s)
        return a_s.prefixes, a_s.prefixes_updated, a_s.as_list

    def fail_retrieval(self, asn, exception):
        def retrieve(a_s):
            if a_s.asn == asn:
                raise exception
            return self.data[a_s.asn]

        self.retrieve.side_effect = retrieve


class GetIrrDataTest(IrrCommandTestCase):
    command = "get_irr_data"

    def test_stores_prefixes_and_as_list_for_all_autonomous_systems(self):
        out, _ = run(self.command)

        for a_s in (self.a1, self.a2, self.a3):
            stored = self.fresh(a_s)
            self.assertIsNotNone(stored.prefixes_updated)
            self.assertEqual(self.data[a_s.asn], stored.prefixes)
            self.assertEqual([a_s.asn, 65099], stored.as_list)
        self.assertEqual(3, self.as_list.call_count)
        for text in ("  - AS65001:", "         1 ipv6", "         2 ipv4", "  2 ASNs in list", "Removed 0 orphaned"):
            self.assertIn(text, out)

    def test_asn_option_selects_a_comma_separated_list(self):
        run(self.command, asn="65001,65003")

        self.assertEqual({65001, 65003}, {c.args[0].asn for c in self.retrieve.call_args_list})
        self.assertIsNone(self.fresh(self.a2).prefixes_updated)
        self.assertEqual([], self.fresh(self.a2).as_list)
        self.assertEqual(self.data[65003], self.fresh(self.a3).prefixes)

    def test_invalid_asn_option_is_an_error(self):
        with self.assertRaisesMessage(CommandError, "65001,x is not a valid list of AS numbers"):
            run(self.command, asn="65001,x")
        self.retrieve.assert_not_called()

    def test_limit_ignores_families_over_the_limit(self):
        out, _ = run(self.command, limit=1)

        # The limit is inclusive: the one IPv4 prefix of AS65002 is kept, the two of AS65001 are dropped
        self.assertEqual(prefixes(["2001:db8:1::/48"]), self.fresh(self.a1).prefixes)
        self.assertEqual(self.data[65002], self.fresh(self.a2).prefixes)
        self.assertIn("         2 ipv4 (ignored)", out)

    def test_unresolvable_prefix_lookup_skips_only_that_autonomous_system(self):
        run(self.command)
        before = self.stored(self.a1)
        self.data[65002] = prefixes(["2001:db8:2::/48"])
        self.fail_retrieval(65001, UnresolvableIRRObjectError("AS-ONE"))

        out, _ = run(self.command)

        self.assertIn("skipped (IRR lookup failed)", out)
        self.assertEqual(before, self.stored(self.a1))
        self.assertEqual(self.data[65002], self.fresh(self.a2).prefixes)

    def test_unresolvable_as_list_lookup_keeps_stored_data_for_that_autonomous_system(self):
        run(self.command)
        before = self.stored(self.a1)
        self.data[65001] = prefixes(["2001:db8:1::/48"])
        self.retrieve.reset_mock()

        def as_list(a_s):
            if a_s.asn == 65001:
                raise UnresolvableIRRObjectError("AS-ONE")
            return [a_s.asn, 65099]

        self.as_list.side_effect = as_list

        out, _ = run(self.command)

        # The new prefixes were retrieved but are discarded along with the AS list
        self.assertIn(65001, {c.args[0].asn for c in self.retrieve.call_args_list})
        self.assertIn("skipped (IRR lookup failed)", out)
        self.assertEqual(before, self.stored(self.a1))
        self.assertEqual([65002, 65099], self.fresh(self.a2).as_list)

    # Only the lookups are checked, not what is stored for the AS afterwards

    def test_disabled_prefix_retrieval_skips_only_the_prefix_lookup(self):
        AutonomousSystem.objects.filter(pk=self.a1.pk).update(retrieve_prefixes=False)

        out, _ = run(self.command)

        self.assertIn("    skipped (prefixes retrieval disabled)", out)
        self.assertNotIn(65001, {c.args[0].asn for c in self.retrieve.call_args_list})
        self.assertIn(65001, {c.args[0].asn for c in self.as_list.call_args_list})

    def test_disabled_as_list_retrieval_skips_only_the_as_list_lookup(self):
        AutonomousSystem.objects.filter(pk=self.a1.pk).update(retrieve_as_list=False)

        out, _ = run(self.command)

        self.assertIn("    skipped (AS list retrieval disabled)", out)
        self.assertNotIn(65001, {c.args[0].asn for c in self.as_list.call_args_list})
        self.assertIn(65001, {c.args[0].asn for c in self.retrieve.call_args_list})

    def test_removes_orphaned_prefixes_and_reports_them(self):
        run(self.command)
        self.assertTrue(PrefixListEntry.objects.filter(prefix="203.0.113.0/24").exists())
        self.data[65002] = prefixes(["2001:db8:2::/48"])  # the IPv4 prefix is no longer linked to any AS

        out, _ = run(self.command)

        self.assertIn("[*] Removed 1 orphaned prefixes", out)
        self.assertFalse(PrefixListEntry.objects.filter(prefix="203.0.113.0/24").exists())

    def test_verbosity_0_is_silent(self):
        self.assertEqual(("", ""), run(self.command, verbosity=0))
        self.assertIsNotNone(self.fresh(self.a1).prefixes_updated)

    def test_no_autonomous_systems(self):
        AutonomousSystem.objects.all().delete()
        out, _ = run(self.command)
        self.assertEqual("[*] Fetching IRR data for autonomous systems\n[*] Removed 0 orphaned prefixes\n", out)


class GrabPrefixesTest(IrrCommandTestCase):
    command = "grab_prefixes"
    notice = "This command is deprecated and will be removed in a future release. Use `get_irr_data` instead.\n"

    def test_prints_deprecation_notice_and_stores_prefixes_only(self):
        out, _ = run(self.command)

        self.assertTrue(out.startswith(self.notice))
        for a_s in (self.a1, self.a2, self.a3):
            self.assertEqual(self.data[a_s.asn], self.fresh(a_s).prefixes)
            self.assertEqual([], self.fresh(a_s).as_list)
        self.as_list.assert_not_called()
        self.assertIn("  - AS65001:", out)

    def test_quiet_output_is_only_the_notice(self):
        self.assertEqual((self.notice, ""), run(self.command, verbosity=0))
        self.assertIsNotNone(self.fresh(self.a1).prefixes_updated)

    def test_no_autonomous_systems(self):
        AutonomousSystem.objects.all().delete()
        self.assertEqual((self.notice + "[*] Fetching prefixes for autonomous systems\n", ""), run(self.command))

    def test_limit_ignores_families_over_the_limit(self):
        out, _ = run(self.command, limit=1)

        self.assertEqual(prefixes(["2001:db8:1::/48"]), self.fresh(self.a1).prefixes)
        self.assertEqual(self.data[65002], self.fresh(self.a2).prefixes)
        self.assertIn("         2 ipv4 (ignored)", out)

    def test_disabled_retrieval_keeps_stored_prefixes(self):
        run(self.command)
        before = self.stored(self.a1)
        AutonomousSystem.objects.filter(pk=self.a1.pk).update(retrieve_prefixes=False)
        self.retrieve.reset_mock()

        out, _ = run(self.command)

        # The AS is skipped before anything is written
        self.assertIn("skipped (prefixes retrieval disabled)", out)
        self.assertNotIn(65001, {c.args[0].asn for c in self.retrieve.call_args_list})
        self.assertEqual(before, self.stored(self.a1))

    def test_unresolvable_irr_object_skips_only_that_autonomous_system(self):
        run(self.command)
        before = self.stored(self.a1)
        self.data[65002] = prefixes(["2001:db8:2::/48"])
        self.fail_retrieval(65001, UnresolvableIRRObjectError("AS-ONE"))

        out, _ = run(self.command)

        self.assertIn("skipped (IRR lookup failed)", out)
        self.assertEqual(before, self.stored(self.a1))
        self.assertEqual(self.data[65002], self.fresh(self.a2).prefixes)
        self.assertEqual(self.data[65003], self.fresh(self.a3).prefixes)

    def test_value_error_from_retrieval_is_a_command_error(self):
        self.fail_retrieval(65002, ValueError("bad as-set"))

        with self.assertRaisesMessage(CommandError, "bad as-set"):
            run(self.command)

        self.assertIsNone(self.fresh(self.a3).prefixes_updated)

    def test_orphaned_prefixes_are_not_removed(self):
        run(self.command)
        self.data[65002] = prefixes(["2001:db8:2::/48"])

        out, _ = run(self.command)

        self.assertNotIn("orphaned", out)
        self.assertTrue(PrefixListEntry.objects.filter(prefix="203.0.113.0/24").exists())

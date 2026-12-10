from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase

from bgp.models import Relationship
from devices.enums import DeviceStatus
from devices.models import Platform, Router
from net.models import Connection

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

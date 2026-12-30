import ipaddress
from unittest.mock import MagicMock, patch

from django.test import TestCase
from napalm.base import NetworkDriver
from napalm.base.exceptions import LockError, MergeConfigException

from bgp.models import Community, Relationship, RoutingPolicy
from net.models import Connection
from peering.enums import BGPSessionStatus, BGPState
from peering.models import (
    AutonomousSystem,
    BGPGroup,
    DirectPeeringSession,
    InternetExchange,
    InternetExchangePeeringSession,
)
from utils.testing import load_json

from ..enums import *
from ..models import *


class ConfigurationTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.template = Configuration.objects.create(name="Test", template="{{ test }}")

    def test_render(self):
        self.assertEqual(self.template.render({"test": "test"}), "test")
        self.template.template = "{% for i in range(5) %}\n{{ i }}\n{% endfor %}"
        self.assertEqual(self.template.render({}), "\n0\n\n1\n\n2\n\n3\n\n4\n")
        self.template.jinja2_trim = True
        self.assertEqual(self.template.render({}), "0\n1\n2\n3\n4\n")


class PlatformTest(TestCase):
    def test_password_encryption_decryption(self):
        clear_text_password = "mypassword"
        junos = Platform.objects.filter(password_algorithm=PasswordAlgorithm.JUNIPER_TYPE9).first()
        encrypted_password = junos.encrypt_password(password=clear_text_password)
        self.assertNotEqual(clear_text_password, encrypted_password)
        self.assertEqual(clear_text_password, junos.decrypt_password(password=encrypted_password))

        cisco = Platform.objects.filter(password_algorithm=PasswordAlgorithm.CISCO_TYPE7).first()
        encrypted_password = cisco.encrypt_password(password=clear_text_password)
        self.assertNotEqual(clear_text_password, encrypted_password)
        self.assertEqual(clear_text_password, cisco.decrypt_password(password=encrypted_password))

        arista = Platform.objects.filter(password_algorithm=PasswordAlgorithm.ARISTA_TYPE7).first()
        encryption_key = "192.0.2.1"
        encrypted_password = arista.encrypt_password(password=clear_text_password, key=encryption_key)
        self.assertNotEqual(clear_text_password, encrypted_password)
        self.assertEqual(
            clear_text_password,
            arista.decrypt_password(password=encrypted_password, key=encryption_key),
        )

        Platform.objects.create(name="Wrong OS", slug="wrong-os")
        wrong = Platform.objects.filter(password_algorithm="").first()
        encrypted_password = wrong.encrypt_password(password=clear_text_password)
        self.assertEqual(clear_text_password, encrypted_password)
        self.assertEqual(clear_text_password, wrong.decrypt_password(password=encrypted_password))


class RouterTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.local_as = AutonomousSystem.objects.create(asn=64500, name="Autonomous System", affiliated=True)
        cls.bgp_neighbors_detail = load_json("devices/tests/fixtures/get_bgp_neighbors_detail.json")
        cls.router = Router.objects.create(
            local_autonomous_system=cls.local_as,
            name="Test",
            hostname="test.example.com",
            status=DeviceStatus.ENABLED,
            poll_bgp_sessions_state=True,
        )

    def test_is_usable_for_task(self):
        self.assertFalse(self.router.is_usable_for_task())

    def test_get_configuration_context(self):
        for i in range(1, 6):
            AutonomousSystem.objects.create(asn=i, name=f"Test {i}")
        bgp_group = BGPGroup.objects.create(name="Test Group", slug="testgroup")
        relationship_private_peering = Relationship.objects.create(name="Private Peering", slug="private-peering")
        for i in range(1, 6):
            DirectPeeringSession.objects.create(
                local_autonomous_system=self.local_as,
                local_ip_address="192.0.2.1",
                autonomous_system=AutonomousSystem.objects.get(asn=i),
                bgp_group=bgp_group,
                relationship=relationship_private_peering,
                ip_address=f"10.0.0.{i}",
                status=(BGPSessionStatus.ENABLED if bool(i % 2) else BGPSessionStatus.DISABLED),
                router=self.router,
            )
        ixp = InternetExchange.objects.create(local_autonomous_system=self.local_as, name="Test IX", slug="test-ix")
        ixp_connection = Connection.objects.create(vlan=2000, internet_exchange_point=ixp, router=self.router)
        for i in range(1, 6):
            InternetExchangePeeringSession.objects.create(
                autonomous_system=AutonomousSystem.objects.get(asn=i),
                ixp_connection=ixp_connection,
                ip_address=f"2001:db8::{i}",
                status=(BGPSessionStatus.ENABLED if bool(i % 2) else BGPSessionStatus.DISABLED),
            )
            InternetExchangePeeringSession.objects.create(
                autonomous_system=AutonomousSystem.objects.get(asn=i),
                ixp_connection=ixp_connection,
                ip_address=f"192.0.2.{i}",
                status=(BGPSessionStatus.ENABLED if bool(i % 2) else BGPSessionStatus.DISABLED),
            )

        # Generate expected result
        expected = {
            "autonomous_systems": AutonomousSystem.objects.exclude(pk=self.local_as.pk),
            "bgp_groups": BGPGroup.objects.all(),
            "internet_exchange_points": InternetExchange.objects.all(),
            "local_as": self.local_as,
            "routing_policies": RoutingPolicy.objects.none(),
            "communities": Community.objects.none(),
            "router": self.router,
        }

        self.assertEqual(sorted(self.router.get_configuration_context()), sorted(expected))

    def test_napalm_bgp_neighbors_to_peer_list(self):
        # Expected results
        expected = [0, 0, 1, 2, 3, 2, 2]

        napalm_dicts_list = [
            # If None or empty dict passed, returned value must be empty list
            None,
            {},
            # List size must match peers number including VRFs
            {"global": {"peers": {"192.0.2.1": {"remote_as": 64500}}}},
            {
                "global": {"peers": {"192.0.2.1": {"remote_as": 64500}}},
                "vrf": {"peers": {"198.51.100.1": {"remote_as": 64501}}},
            },
            {
                "global": {"peers": {"192.0.2.1": {"remote_as": 64500}}},
                "vrf0": {"peers": {"198.51.100.1": {"remote_as": 64501}}},
                "vrf1": {"peers": {"203.0.113.1": {"remote_as": 64502}}},
            },
            # If peer does not have remote_as field, it must be ignored
            {
                "global": {"peers": {"192.0.2.1": {"remote_as": 64500}}},
                "vrf0": {"peers": {"198.51.100.1": {"remote_as": 64501}}},
                "vrf1": {"peers": {"203.0.113.1": {"not_valid": 64502}}},
            },
            # If an IP address appears more than one time, only the first
            # occurence  must be retained
            {
                "global": {"peers": {"192.0.2.1": {"remote_as": 64500}}},
                "vrf0": {"peers": {"198.51.100.1": {"remote_as": 64501}}},
                "vrf1": {"peers": {"198.51.100.1": {"remote_as": 64502}}},
            },
        ]

        # Create a router
        router = Router.objects.create(
            name="test",
            hostname="test.example.com",
            status=DeviceStatus.ENABLED,
            local_autonomous_system=AutonomousSystem.objects.create(
                asn=64510, name="Autonomous System", affiliated=True
            ),
        )

        # Run test cases
        for i in range(len(expected)):
            self.assertEqual(
                expected[i],
                len(router._napalm_bgp_neighbors_to_peer_list(napalm_dicts_list[i])),
            )

    def test_bgp_neighbors_detail_as_list(self):
        expected = [
            ("192.0.2.2", "192.0.2.1"),
            ("2001:db8::2", "2001:db8::1"),
            ("192.168.1.2", "192.168.1.1"),
        ]
        self.assertEqual(
            expected,
            [
                (n["local_address"], n["remote_address"])
                for n in self.router.bgp_neighbors_detail_as_list(self.bgp_neighbors_detail)
            ],
        )

    def test_find_bgp_neighbor_detail(self):
        self.assertIsNone(self.router.find_bgp_neighbor_detail(self.bgp_neighbors_detail, "192.0.2.250"))
        self.assertIsNone(
            self.router.find_bgp_neighbor_detail(self.bgp_neighbors_detail, ipaddress.ip_address("192.0.2.250"))
        )
        self.assertIsNotNone(self.router.find_bgp_neighbor_detail(self.bgp_neighbors_detail, "192.0.2.1"))
        self.assertIsNotNone(
            self.router.find_bgp_neighbor_detail(self.bgp_neighbors_detail, ipaddress.ip_address("192.0.2.1"))
        )
        self.assertIsNone(self.router.find_bgp_neighbor_detail(self.bgp_neighbors_detail, "2001:db8::1337"))
        self.assertIsNone(
            self.router.find_bgp_neighbor_detail(self.bgp_neighbors_detail, ipaddress.ip_address("2001:db8::1337"))
        )
        self.assertIsNotNone(self.router.find_bgp_neighbor_detail(self.bgp_neighbors_detail, "2001:db8::1"))
        self.assertIsNotNone(
            self.router.find_bgp_neighbor_detail(self.bgp_neighbors_detail, ipaddress.ip_address("2001:db8::1"))
        )

    def test_poll_bgp_sessions(self):
        with patch(
            "devices.models.Router.get_bgp_neighbors_detail",
            return_value=load_json("devices/tests/fixtures/get_bgp_neighbors_detail.json"),
        ):
            self.assertTupleEqual((False, 0), self.router.poll_bgp_sessions())

            autonomous_system = AutonomousSystem.objects.create(asn=64666, name="Poll Testing")
            group = BGPGroup.objects.create(name="Poll Testing", slug="poll-testing")
            relationship = Relationship.objects.create(name="Poll Testing", slug="poll-testing")
            self.router.platform = Platform.objects.get(slug="juniper-junos")
            self.router.save()
            session = DirectPeeringSession.objects.create(
                local_autonomous_system=self.local_as,
                local_ip_address="2001:db8::2/126",
                autonomous_system=autonomous_system,
                bgp_group=group,
                relationship=relationship,
                ip_address="2001:db8::1/126",
                status=BGPSessionStatus.ENABLED,
                router=self.router,
            )

            self.assertTupleEqual((True, 1), self.router.poll_bgp_sessions())
            session.refresh_from_db()
            self.assertEqual(567_257, session.received_prefix_count)

            session = DirectPeeringSession.objects.create(
                local_autonomous_system=self.local_as,
                local_ip_address="192.168.1.2",
                autonomous_system=autonomous_system,
                bgp_group=group,
                relationship=relationship,
                ip_address="192.168.1.1",
                status=BGPSessionStatus.ENABLED,
                router=self.router,
            )
            self.router.poll_bgp_sessions()
            session.refresh_from_db()
            self.assertEqual(BGPState.IDLE, session.bgp_state)

    def test_set_napalm_configuration_unusable_router(self):
        self.assertFalse(self.router.is_usable_for_task())
        with (
            patch.object(Router, "get_napalm_device") as get_device,
            patch.object(Router, "open_napalm_device") as open_device,
        ):
            error, changes = self.router.set_napalm_configuration("set system host-name test")
        self.assertEqual("device is unusable (check state or platform), cannot deploy config", error)
        self.assertIsNone(changes)
        get_device.assert_not_called()
        open_device.assert_not_called()

    def test_set_napalm_configuration_empty(self):
        router = Router.objects.create(
            local_autonomous_system=self.local_as,
            name="Usable",
            hostname="usable.example.com",
            status=DeviceStatus.ENABLED,
            platform=Platform.objects.get(slug="juniper-junos"),
        )
        self.assertTrue(router.is_usable_for_task())

        for config in (None, {}, "", "  \n\t "):
            with (
                self.subTest(config=config),
                patch.object(Router, "get_napalm_device") as get_device,
                patch.object(Router, "open_napalm_device") as open_device,
            ):
                error, changes = router.set_napalm_configuration(config)
                self.assertEqual("no configuration found to be merged", error)
                self.assertIsNone(changes)
                get_device.assert_not_called()
                open_device.assert_not_called()

    def _merge_with_failing_load(self, exception):
        device = MagicMock(spec=NetworkDriver)
        device.load_merge_candidate.side_effect = exception
        with (
            patch.object(Router, "is_usable_for_task", return_value=True),
            patch.object(Router, "get_napalm_device", return_value=device),
            patch.object(Router, "open_napalm_device", return_value=True),
            patch.object(Router, "close_napalm_device", return_value=True),
        ):
            error, changes = self.router.set_napalm_configuration("set system host-name test", commit=True)
        return device, error, changes

    def test_set_napalm_configuration_failed_load(self):
        device, error, changes = self._merge_with_failing_load(LockError("configuration database modified"))
        self.assertEqual("configuration database modified", error)
        self.assertIsNone(changes)
        device.discard_config.assert_not_called()
        device.commit_config.assert_not_called()

        device, error, changes = self._merge_with_failing_load(MergeConfigException("syntax error"))
        self.assertEqual("syntax error", error)
        self.assertIsNone(changes)
        device.discard_config.assert_called_once()
        device.commit_config.assert_not_called()

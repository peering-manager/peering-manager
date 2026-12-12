import ipaddress
import json
from unittest.mock import patch

import yaml
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase

from bgp.enums import CommunityType
from bgp.models import Community, Relationship, RoutingPolicy
from devices.enums import DeviceStatus
from devices.models import Configuration, Platform, Router
from extras.models import ExportTemplate, Tag
from messaging.models import Contact, ContactAssignment, ContactRole, Email
from net.enums import ConnectionStatus
from net.models import BFD, Connection
from peering.enums import BGPGroupStatus, BGPSessionStatus
from peering.models import (
    AutonomousSystem,
    BGPGroup,
    DirectPeeringSession,
    InternetExchange,
    InternetExchangePeeringSession,
)
from peering.tests.mocked_data import mocked_subprocess_popen, mocked_subprocess_popen_as_list
from peering.tests.test_services import PeeringServicesTestMixin
from peering_manager.enums import IPFamily
from peering_manager.jinja2 import FILTER_DICT, render_jinja2
from peeringdb.enums import Protocol
from peeringdb.models import InternetExchange as PeeringDBInternetExchange
from peeringdb.models import IXLan, IXLanPrefix, NetworkIXLan
from peeringdb.models import Organization as PeeringDBOrganization


class Jinja2SandboxTestCase(TestCase):
    """
    Ensure that the Jinja2 environment does not expose harmful components.
    """

    def render(self, template):
        return render_jinja2(template, {"dataset": AutonomousSystem.objects.all()})

    def test_database_access_is_blocked(self):
        for template in (
            "{{ dataset.query.get_compiler(using='default').connection.cursor() }}",
            "{{ dataset.model.objects.raw('SELECT 1') }}",
            "{{ dataset.extra(where=['1=1']) }}",
        ):
            with self.subTest(template=template):
                self.assertIn("SecurityError", self.render(template))

    def test_queryset_and_relations_still_work(self):
        a_s = AutonomousSystem.objects.create(asn=64510, name="Test")
        a_s.tags.add(Tag.objects.create(name="Tag 1", slug="tag-1"))
        self.assertEqual("1", self.render("{{ dataset.count() }}").strip())
        self.assertEqual("tag-1", self.render("{{ dataset.first().tags.first().slug }}").strip())

    def test_filters_cannot_reach_database_access(self):
        for template in (
            "{{ [dataset] | iterate('query') | list }}",
            "{{ [dataset] | filter(query=1) | list }}",
            "{{ [dataset] | iterate('__dict__') | list }}",
            "{{ [dataset] | iterate('__class__') | list }}",
        ):
            with self.subTest(template=template):
                self.assertIn("SecurityError", self.render(template))

    def test_filters_read_normal_attributes(self):
        AutonomousSystem.objects.create(asn=64510, name="Test")
        self.assertIn("64510", self.render("{{ dataset | iterate('asn') | list }}"))


class Jinja2FilterTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.tags = [
            Tag(name="Tag 1", slug="tag-1"),
            Tag(name="Tag 2", slug="tag-2"),
            Tag(name="Tag 3", slug="tag-3"),
        ]
        Tag.objects.bulk_create(cls.tags)
        cls.routing_policies = [
            RoutingPolicy(name="Reject All", slug="reject-all", weight=255),
            RoutingPolicy(name="Accept All", slug="accept-all", weight=255),
            RoutingPolicy(name="Import Known Prefixes", slug="import-known-prefixes", weight=128),
            RoutingPolicy(name="Export Supernets", slug="export-supernets", weight=64),
            RoutingPolicy(
                name="Export Deaggregated v4",
                slug="export-deaggregated-v4",
                address_family=IPFamily.IPV4,
            ),
            RoutingPolicy(
                name="Export Deaggregated v6",
                slug="export-deaggregated-v6",
                address_family=IPFamily.IPV6,
            ),
        ]
        RoutingPolicy.objects.bulk_create(cls.routing_policies)
        cls.communities = [
            Community(name="Learnt from IXP", slug="learnt-from-ixp", value="123:1"),
            Community(
                name="Learnt from direct peer",
                slug="learnt-from-direct-peer",
                value="123:2",
            ),
            Community(
                name="Learnt from transit",
                slug="learnt-from-transit",
                value="123:3",
                type=CommunityType.INGRESS,
            ),
            Community(name="In", slug="in", value="123:10", type=CommunityType.INGRESS),
            Community(name="Out", slug="out", value="123:11", type=CommunityType.EGRESS),
            Community(
                name="Both",
                slug="both",
                value="123:12",
                type=CommunityType.INGRESS_EGRESS,
            ),
        ]
        Community.objects.bulk_create(cls.communities)
        AutonomousSystem.objects.create(asn=64520, name="Useless")
        cls.local_as = AutonomousSystem.objects.create(asn=65534, name="Local")
        cls.a_s = AutonomousSystem.objects.create(asn=64510, name="Test", ipv6_max_prefixes=100)
        cls.a_s.import_routing_policies.add(RoutingPolicy.objects.get(slug="import-known-prefixes"))
        cls.a_s.export_routing_policies.add(
            RoutingPolicy.objects.get(slug="export-supernets"),
            RoutingPolicy.objects.get(slug="export-deaggregated-v4"),
            RoutingPolicy.objects.get(slug="export-deaggregated-v6"),
        )
        cls.a_s.communities.add(Community.objects.get(slug="learnt-from-transit"))
        cls.a_s.tags.add(*cls.tags)
        cls.router = Router.objects.create(
            name="test",
            hostname="test.example.com",
            local_context_data={"foo": "bar", "nested": {"inside": True}},
        )
        cls.ixp = InternetExchange.objects.create(
            local_autonomous_system=AutonomousSystem.objects.create(
                asn=64500, name="Autonomous System", affiliated=True
            ),
            name="Test IXP",
            slug="test-ixp",
        )
        cls.ixp.import_routing_policies.add(RoutingPolicy.objects.get(slug="reject-all"))
        cls.ixp.export_routing_policies.add(RoutingPolicy.objects.get(slug="reject-all"))
        cls.ixp.communities.add(Community.objects.get(slug="learnt-from-ixp"))
        cls.ixp_connection = Connection.objects.create(
            vlan=10,
            internet_exchange_point=cls.ixp,
            mac_address="00:1b:77:49:54:fd",
            ipv4_address="192.0.2.10",
            ipv6_address="2001:db8::a",
            router=cls.router,
        )
        cls.session6 = InternetExchangePeeringSession.objects.create(
            autonomous_system=cls.a_s,
            ixp_connection=cls.ixp_connection,
            ip_address="2001:db8::1",
            password="mypassword",
        )
        cls.session4 = InternetExchangePeeringSession.objects.create(
            autonomous_system=cls.a_s,
            ixp_connection=cls.ixp_connection,
            ip_address="192.0.2.1",
            password="mypassword",
        )
        cls.rs_session6 = InternetExchangePeeringSession.objects.create(
            autonomous_system=cls.a_s,
            ixp_connection=cls.ixp_connection,
            ip_address="2001:db8::ffff",
            is_route_server=True,
        )
        cls.rs_session4 = InternetExchangePeeringSession.objects.create(
            autonomous_system=cls.a_s,
            ixp_connection=cls.ixp_connection,
            ip_address="192.0.2.255",
            is_route_server=True,
        )
        cls.session6.import_routing_policies.add(RoutingPolicy.objects.get(slug="accept-all"))
        cls.session6.export_routing_policies.add(
            RoutingPolicy.objects.get(slug="accept-all"),
            RoutingPolicy.objects.get(slug="export-supernets"),
        )
        cls.contact = Contact.objects.create(name="Contact 1")
        cls.contact_role = ContactRole.objects.create(name="Contact Role 1", slug="contact-role-1")
        ContactAssignment.objects.create(object=cls.a_s, contact=cls.contact, role=cls.contact_role)
        cls.relationship_customer = Relationship.objects.create(name="Transit Customer", slug="transit-customer")
        cls.relationship_peer = Relationship.objects.create(name="Private Peer", slug="private-peer")
        DirectPeeringSession.objects.create(
            local_autonomous_system=cls.local_as,
            autonomous_system=cls.a_s,
            local_ip_address="192.0.2.100",
            ip_address="192.0.2.101",
            relationship=cls.relationship_customer,
        )

    def test_ipv4(self):
        self.assertTrue(FILTER_DICT["ipv4"](self.session4.ip_address))
        self.assertTrue(FILTER_DICT["ipv4"](self.ixp_connection.ipv4_address))
        self.assertFalse(FILTER_DICT["ipv4"](self.session6.ip_address))
        self.assertFalse(FILTER_DICT["ipv4"](self.ixp_connection.ipv6_address))
        self.assertFalse(FILTER_DICT["ipv4"]("notanip"))

    def test_ipv6(self):
        self.assertTrue(FILTER_DICT["ipv6"](self.session6.ip_address))
        self.assertTrue(FILTER_DICT["ipv6"](self.ixp_connection.ipv6_address))
        self.assertFalse(FILTER_DICT["ipv6"](self.session4.ip_address))
        self.assertFalse(FILTER_DICT["ipv6"](self.ixp_connection.ipv4_address))
        self.assertFalse(FILTER_DICT["ipv6"]("notanip"))

    def test_ip(self):
        ip6 = "2001:db8::1"
        self.session6.ip_address = ip6
        self.assertEqual(ip6, FILTER_DICT["ip"](self.session6))
        self.session6.ip_address = ipaddress.ip_address(ip6)
        self.assertEqual(ip6, FILTER_DICT["ip"](self.session6))
        self.session6.ip_address = ipaddress.ip_interface(f"{ip6}/64")
        self.assertEqual(ip6, FILTER_DICT["ip"](self.session6))
        self.assertEqual(ip6, FILTER_DICT["ip"](ip6))
        self.assertEqual(ip6, FILTER_DICT["ip"](f"{ip6}/64"))
        self.assertEqual(ip6, FILTER_DICT["ip"](ipaddress.ip_address(ip6)))
        self.assertEqual(ip6, FILTER_DICT["ip"](ipaddress.ip_interface(f"{ip6}/64")))

        ip4 = "192.0.2.10"
        self.session4.ip_address = ip4
        self.assertEqual(ip4, FILTER_DICT["ip"](self.session4))
        self.session4.ip_address = ipaddress.ip_address(ip4)
        self.assertEqual(ip4, FILTER_DICT["ip"](self.session4))
        self.session4.ip_address = ipaddress.ip_interface(f"{ip4}/24")
        self.assertEqual(ip4, FILTER_DICT["ip"](self.session4))
        self.assertEqual(ip4, FILTER_DICT["ip"](ip4))
        self.assertEqual(ip4, FILTER_DICT["ip"](f"{ip4}/24"))
        self.assertEqual(ip4, FILTER_DICT["ip"](ipaddress.ip_address(ip4)))
        self.assertEqual(ip4, FILTER_DICT["ip"](ipaddress.ip_interface(f"{ip4}/24")))

        self.assertListEqual([ip6, ip4], FILTER_DICT["ip"]([self.session6, self.session4]))

        with self.assertRaises(ValueError):
            FILTER_DICT["ip"]("notanip")

    def test_ip_version(self):
        self.assertEqual(6, FILTER_DICT["ip_version"](self.session6))
        self.assertEqual(4, FILTER_DICT["ip_version"](self.session4))

    def test_local_ips(self):
        self.assertEqual(
            Connection.objects.get(pk=self.ixp_connection.pk).ipv4_address,
            FILTER_DICT["local_ips"](InternetExchangePeeringSession.objects.get(pk=self.session4.pk)),
        )
        self.assertEqual(
            Connection.objects.get(pk=self.ixp_connection.pk).ipv6_address,
            FILTER_DICT["local_ips"](InternetExchangePeeringSession.objects.get(pk=self.session6.pk)),
        )
        self.assertListEqual(
            [
                Connection.objects.get(pk=self.ixp_connection.pk).ipv4_address,
                Connection.objects.get(pk=self.ixp_connection.pk).ipv6_address,
            ],
            FILTER_DICT["local_ips"](InternetExchange.objects.get(pk=self.ixp.pk)),
        )
        self.assertListEqual(
            [Connection.objects.get(pk=self.ixp_connection.pk).ipv6_address],
            FILTER_DICT["local_ips"](InternetExchange.objects.get(pk=self.ixp.pk), 6),
        )
        self.assertListEqual(
            [Connection.objects.get(pk=self.ixp_connection.pk).ipv4_address],
            FILTER_DICT["local_ips"](InternetExchange.objects.get(pk=self.ixp.pk), 4),
        )
        self.assertIsNone(FILTER_DICT["local_ips"](Connection.objects.get(pk=self.ixp_connection.pk)))

    def test_mac(self):
        self.assertEqual("00:1b:77:49:54:fd", FILTER_DICT["mac"](self.ixp_connection))
        self.assertEqual("00:1b:77:49:54:fd", FILTER_DICT["mac"]("00:1b:77:49:54:fd"))
        self.assertEqual("001b.7749.54fd", FILTER_DICT["mac"]("00:1b:77:49:54:fd", "cisco"))
        self.assertEqual("001b774954fd", FILTER_DICT["mac"]("00:1b:77:49:54:fd", "bare"))
        with self.assertRaises(ValueError):
            self.assertEqual("", FILTER_DICT["mac"](""))

    def test_inherited_status(self):
        self.assertEqual(BGPSessionStatus.ENABLED, FILTER_DICT["inherited_status"](self.session6))
        self.router.status = DeviceStatus.MAINTENANCE
        self.assertEqual(BGPSessionStatus.MAINTENANCE, FILTER_DICT["inherited_status"](self.session6))
        self.ixp_connection.status = ConnectionStatus.DISABLED
        # Inherit from connection
        self.assertEqual(BGPSessionStatus.DISABLED, FILTER_DICT["inherited_status"](self.session6))
        self.assertEqual(DeviceStatus.MAINTENANCE, FILTER_DICT["inherited_status"](self.router))
        self.assertEqual(
            ConnectionStatus.DISABLED,
            FILTER_DICT["inherited_status"](self.ixp_connection),
        )
        # Inherit from router
        self.ixp_connection.status = ConnectionStatus.ENABLED
        self.assertEqual(
            ConnectionStatus.MAINTENANCE,
            FILTER_DICT["inherited_status"](self.ixp_connection),
        )
        self.ixp.status = BGPGroupStatus.MAINTENANCE
        self.assertEqual(BGPGroupStatus.MAINTENANCE, FILTER_DICT["inherited_status"](self.ixp))
        # Inherit from IXP
        self.assertEqual(
            ConnectionStatus.MAINTENANCE,
            FILTER_DICT["inherited_status"](self.ixp_connection),
        )
        self.assertEqual(BGPSessionStatus.MAINTENANCE, FILTER_DICT["inherited_status"](self.session6))
        # Inherit from BGP group first, then from router
        direct_session = DirectPeeringSession(bgp_group=BGPGroup(status=BGPGroupStatus.DISABLED), router=self.router)
        self.assertEqual(BGPSessionStatus.DISABLED, FILTER_DICT["inherited_status"](direct_session))
        direct_session.bgp_group = None
        self.assertEqual(BGPSessionStatus.MAINTENANCE, FILTER_DICT["inherited_status"](direct_session))

    def test_max_prefix(self):
        self.assertEqual(100, FILTER_DICT["max_prefix"](self.session6))
        self.assertEqual(0, FILTER_DICT["max_prefix"](self.session4))

    def test_filter(self):
        sessions = InternetExchangePeeringSession.objects.all()
        filtered = FILTER_DICT["filter"](sessions, ip_address__family=6)
        self.assertEqual(4, FILTER_DICT["length"](sessions))
        self.assertEqual(2, FILTER_DICT["length"](filtered))

        policies = [
            RoutingPolicy.objects.get(slug="export-deaggregated-v4"),
            RoutingPolicy.objects.get(slug="export-deaggregated-v6"),
        ]
        filtered = FILTER_DICT["filter"](policies, address_family=6)
        self.assertEqual(1, FILTER_DICT["length"](filtered))

        communities = FILTER_DICT["merge_communities"](self.session6)
        filtered = FILTER_DICT["filter"](communities, type=CommunityType.INGRESS)
        self.assertEqual(1, FILTER_DICT["length"](filtered))
        filtered = FILTER_DICT["filter"](communities, type=CommunityType.EGRESS)
        self.assertEqual(0, FILTER_DICT["length"](filtered))
        filtered = FILTER_DICT["filter"](communities, type=None)
        self.assertEqual(1, FILTER_DICT["length"](filtered))

    def test_get(self):
        ixps = InternetExchange.objects.all()
        self.assertIsInstance(FILTER_DICT["get"](ixps, pk=self.ixp.pk), InternetExchange)
        sessions = InternetExchangePeeringSession.objects.all()
        self.assertIsInstance(
            FILTER_DICT["get"](sessions, ip_address="2001:db8::1"),
            InternetExchangePeeringSession,
        )
        self.assertEqual(0, len(FILTER_DICT["get"](sessions, ip_address="2001:a::a")))

    def test_unique(self):
        sessions = InternetExchangePeeringSession.objects.all()
        self.assertEqual(1, len(FILTER_DICT["unique_items"](sessions, "autonomous_system")))
        self.assertEqual(4, len(FILTER_DICT["unique_items"](sessions, "ip_address")))

    def test_iterate(self):
        routing_policies = RoutingPolicy.objects.all()
        slugs = list(FILTER_DICT["iterate"](routing_policies, "slug"))
        self.assertListEqual([rp.slug for rp in routing_policies], slugs)

    def test_length(self):
        self.assertEqual(6, FILTER_DICT["length"](RoutingPolicy.objects.all()))
        self.assertEqual(0, FILTER_DICT["length"](RoutingPolicy.objects.none()))

    def test_type7_password(self):
        self.assertEqual(
            "04480E051A33490C1E0F",
            FILTER_DICT["cisco_password"]("7 04480E051A33490C1E0F"),
        )
        self.assertEqual(
            "D5A81E1EF5D58A23",
            FILTER_DICT["arista_password"]("7 D5A81E1EF5D58A23"),
        )

    def test_iter_export_policies(self):
        self.assertListEqual(
            [
                RoutingPolicy.objects.get(slug="accept-all"),
                RoutingPolicy.objects.get(slug="export-supernets"),
            ],
            FILTER_DICT["iter_export_policies"](self.session6),
        )
        self.assertListEqual(
            ["accept-all", "export-supernets"],
            FILTER_DICT["iter_export_policies"](self.session6, field="slug"),
        )
        self.assertListEqual(
            [RoutingPolicy.objects.get(slug="reject-all")],
            FILTER_DICT["iter_export_policies"](self.ixp),
        )
        self.ixp.export_routing_policies.add(
            RoutingPolicy.objects.get(slug="export-deaggregated-v4"),
            RoutingPolicy.objects.get(slug="export-deaggregated-v6"),
        )
        self.assertListEqual(
            [
                RoutingPolicy.objects.get(slug="reject-all"),
                RoutingPolicy.objects.get(slug="export-deaggregated-v6"),
            ],
            FILTER_DICT["iter_export_policies"](self.ixp, family=6),
        )

    def test_iter_import_policies(self):
        self.assertListEqual(
            [RoutingPolicy.objects.get(slug="accept-all")],
            FILTER_DICT["iter_import_policies"](self.session6),
        )
        self.assertListEqual(
            ["accept-all"],
            FILTER_DICT["iter_import_policies"](self.session6, field="slug"),
        )
        self.assertListEqual(
            [RoutingPolicy.objects.get(slug="reject-all")],
            FILTER_DICT["iter_import_policies"](self.ixp),
        )
        self.ixp.import_routing_policies.add(
            RoutingPolicy.objects.get(slug="export-deaggregated-v4"),
            RoutingPolicy.objects.get(slug="export-deaggregated-v6"),
        )
        self.assertListEqual(
            [
                RoutingPolicy.objects.get(slug="reject-all"),
                RoutingPolicy.objects.get(slug="export-deaggregated-v4"),
            ],
            FILTER_DICT["iter_import_policies"](self.ixp, family=4),
        )

    def test_merge_export_policies(self):
        self.assertListEqual(
            [
                RoutingPolicy.objects.get(slug="accept-all"),
                RoutingPolicy.objects.get(slug="export-supernets"),
                RoutingPolicy.objects.get(slug="export-deaggregated-v6"),
                RoutingPolicy.objects.get(slug="reject-all"),
            ],
            FILTER_DICT["merge_export_policies"](self.session6),
        )

    def test_merge_import_policies(self):
        self.assertListEqual(
            [
                RoutingPolicy.objects.get(slug="accept-all"),
                RoutingPolicy.objects.get(slug="import-known-prefixes"),
                RoutingPolicy.objects.get(slug="reject-all"),
            ],
            FILTER_DICT["merge_import_policies"](self.session6),
        )

    def test_communities(self):
        self.assertEqual(1, len(FILTER_DICT["communities"](self.ixp)))
        self.assertEqual(0, len(FILTER_DICT["communities"](self.session6)))
        self.assertEqual(0, len(FILTER_DICT["communities"](self.router)))

        # Filtering by direction, the combined community matching both ways
        ingress = Community.objects.get(slug="in")
        egress = Community.objects.get(slug="out")
        both = Community.objects.get(slug="both")
        self.ixp.communities.add(ingress, egress, both)

        self.assertEqual(4, len(FILTER_DICT["communities"](self.ixp)))
        self.assertEqual(
            {ingress, both},
            set(FILTER_DICT["communities"](self.ixp, direction=CommunityType.INGRESS)),
        )
        self.assertEqual(
            {egress, both},
            set(FILTER_DICT["communities"](self.ixp, direction=CommunityType.EGRESS)),
        )

        with self.assertRaises(ValueError):
            FILTER_DICT["communities"](self.ixp, direction="nonsense")

    def test_merge_communities(self):
        self.assertEqual(2, len(FILTER_DICT["merge_communities"](self.session6)))

    def test_contact(self):
        self.assertEqual(self.contact, FILTER_DICT["contact"](self.a_s, "Contact Role 1"))
        self.assertEqual(self.contact, FILTER_DICT["contact"](self.session6, "Contact Role 1"))
        self.assertIsNone(FILTER_DICT["contact"](self.session6, "test"))
        self.assertRaises(AttributeError, FILTER_DICT["contact"], self.router, "test")

    def test_connections(self):
        self.assertEqual(1, FILTER_DICT["connections"](self.ixp).count())
        self.assertEqual(1, FILTER_DICT["connections"](self.router).count())
        self.assertRaises(AttributeError, FILTER_DICT["connections"], self.a_s)

    def test_direct_sessions(self):
        self.assertEqual(1, FILTER_DICT["direct_sessions"](self.a_s).count())
        self.assertEqual(0, FILTER_DICT["direct_sessions"](self.router).count())

    def test_ixp_sessions(self):
        tmp_ixp = InternetExchange.objects.create(
            local_autonomous_system=AutonomousSystem.objects.get(asn=64500),
            name="Temp IXP",
            slug="temp-ixp",
        )
        tmp_ixp_connection = Connection.objects.create(
            vlan=10, internet_exchange_point=tmp_ixp, ipv4_address="192.0.10.10"
        )
        InternetExchangePeeringSession.objects.create(
            autonomous_system=self.a_s,
            ixp_connection=tmp_ixp_connection,
            ip_address="192.0.10.1",
        )

        self.assertEqual(5, FILTER_DICT["ixp_sessions"](self.a_s).count())
        self.assertEqual(2, FILTER_DICT["ixp_sessions"](self.a_s, family=6).count())
        self.assertEqual(3, FILTER_DICT["ixp_sessions"](self.a_s, family=4).count())
        self.assertEqual(4, FILTER_DICT["ixp_sessions"](self.router, ixp=self.ixp).count())
        self.assertEqual(1, FILTER_DICT["ixp_sessions"](self.a_s, ixp=tmp_ixp).count())
        self.assertEqual(4, FILTER_DICT["ixp_sessions"](self.a_s, ixp=self.ixp).count())

    def test_sessions(self):
        self.assertEqual(4, FILTER_DICT["sessions"](self.ixp).count())
        self.assertEqual(2, FILTER_DICT["sessions"](self.ixp, family=6).count())
        self.assertEqual(2, FILTER_DICT["sessions"](self.ixp, family=4).count())

    def test_route_server(self):
        self.assertEqual(2, FILTER_DICT["route_server"](self.ixp).count())

    def test_direct_peers(self):
        self.assertEqual(0, FILTER_DICT["direct_peers"](self.router).count())

    def test_ixp_peers(self):
        self.assertEqual(1, FILTER_DICT["ixp_peers"](self.router).count())
        self.assertEqual(1, FILTER_DICT["ixp_peers"](self.router, "test-ixp").count())

    @patch("peering.functions.subprocess.Popen", side_effect=mocked_subprocess_popen)
    def test_prefix_list(self, mocked_popen):
        a_s = AutonomousSystem.objects.create(asn=65537, name="Mocked", irr_as_set="AS-MOCKED")
        self.assertEqual(
            {
                "ipv6": [{"prefix": "2001:db8::/32", "exact": True}],
                "ipv4": [{"prefix": "203.0.113.0/24", "exact": True}],
            },
            FILTER_DICT["prefix_list"](a_s),
        )
        # The prefixes are now stored, so the next calls must not call the resolver again
        calls = mocked_popen.call_count
        self.assertEqual([{"prefix": "2001:db8::/32", "exact": True}], FILTER_DICT["prefix_list"](a_s, family=6))
        self.assertEqual([{"prefix": "203.0.113.0/24", "exact": True}], FILTER_DICT["prefix_list"](a_s, family=4))
        self.assertEqual(calls, mocked_popen.call_count)

        # An AS-SET without any prefix gives empty lists
        empty = AutonomousSystem.objects.create(asn=65538, name="Empty", irr_as_set="AS-NOPREFIXES")
        self.assertEqual({"ipv6": [], "ipv4": []}, FILTER_DICT["prefix_list"](empty))
        self.assertEqual([], FILTER_DICT["prefix_list"](empty, family=6))
        self.assertEqual([], FILTER_DICT["prefix_list"](empty, family=4))

        # A failing IRR lookup does not raise: the filter returns empty lists and `prefixes_updated` stays unset, so a
        # later call retries
        failing = AutonomousSystem.objects.create(asn=65539, name="Failing", irr_as_set="AS-ERROR")
        self.assertEqual({"ipv6": [], "ipv4": []}, FILTER_DICT["prefix_list"](failing))
        failing.refresh_from_db()
        self.assertIsNone(failing.prefixes_updated)

        # Only AS and IXP have prefixes
        with self.assertRaises(ValueError):
            FILTER_DICT["prefix_list"](self.router)

    def test_prefix_list_ixp(self):
        # Not linked to PeeringDB
        self.assertEqual({}, FILTER_DICT["prefix_list"](self.ixp))
        self.assertEqual([], FILTER_DICT["prefix_list"](self.ixp, family=6))
        self.assertEqual([], FILTER_DICT["prefix_list"](self.ixp, family=4))

        org = PeeringDBOrganization.objects.create(name="Org")
        pdb_ix = PeeringDBInternetExchange.objects.create(name="PDB IX", org=org)
        ixlan = IXLan.objects.create(ix=pdb_ix, name="LAN")
        IXLanPrefix.objects.create(prefix="2001:db8:1::/64", protocol=Protocol.IPV6, ixlan=ixlan)
        IXLanPrefix.objects.create(prefix="192.0.2.0/24", protocol=Protocol.IPV4, ixlan=ixlan)
        linked = InternetExchange.objects.create(
            local_autonomous_system=self.local_as,
            name="Linked IXP",
            slug="linked-ixp",
            peeringdb_ixlan=ixlan,
        )
        self.assertEqual(
            {"ipv6": ["2001:db8:1::/64"], "ipv4": ["192.0.2.0/24"]},
            FILTER_DICT["prefix_list"](linked),
        )
        self.assertEqual(["2001:db8:1::/64"], FILTER_DICT["prefix_list"](linked, family=6))
        self.assertEqual(["192.0.2.0/24"], FILTER_DICT["prefix_list"](linked, family=4))

    @patch("peering.functions.subprocess.Popen", side_effect=mocked_subprocess_popen_as_list)
    def test_as_list(self, mocked_popen):
        a_s = AutonomousSystem.objects.create(asn=65535, name="Mocked", irr_as_set="AS-MOCKED")
        # The AS is added to the list resolved from its AS-SET
        self.assertEqual([65535, 65537, 65538, 65539], FILTER_DICT["as_list"](a_s))
        # Stored on the AS, which is then reused instead of calling the resolver again
        a_s.refresh_from_db()
        self.assertEqual([65535, 65537, 65538, 65539], a_s.as_list)
        calls = mocked_popen.call_count
        self.assertEqual([65535, 65537, 65538, 65539], FILTER_DICT["as_list"](a_s))
        self.assertEqual(calls, mocked_popen.call_count)

        # Several AS-SETs are merged without duplicates
        overlap = AutonomousSystem.objects.create(asn=65536, name="Overlap", irr_as_set="AS-MOCKED AS-MOCKED-OVERLAP")
        self.assertEqual([65536, 65537, 65538, 65539, 65540], FILTER_DICT["as_list"](overlap))

        # No AS-SET means an empty list
        self.assertEqual([], FILTER_DICT["as_list"](AutonomousSystem.objects.create(asn=65540, name="None")))

        # Only AS have an AS list
        with self.assertRaises(ValueError):
            FILTER_DICT["as_list"](self.router)

    def test_strip_irr_sources(self):
        result = FILTER_DICT["strip_irr_sources"](self.a_s)
        self.assertEqual(["AS64510"], result)

        result = FILTER_DICT["strip_irr_sources"](
            AutonomousSystem(asn=64530, name="Test IRR", irr_as_set="RIPE::AS-TEST RADB:AS-OTHER")
        )
        self.assertEqual(sorted(["AS-TEST", "AS-OTHER"]), sorted(result))

        result = FILTER_DICT["strip_irr_sources"](
            AutonomousSystem(
                asn=64531,
                name="Test IRR Dup",
                irr_as_set="RIPE::AS-EXAMPLE RADB:AS-EXAMPLE",
            )
        )
        self.assertEqual(["AS-EXAMPLE"], result)

        result = FILTER_DICT["strip_irr_sources"]("RIPE::AS-TEST")
        self.assertEqual(["AS-TEST"], result)

        result = FILTER_DICT["strip_irr_sources"]("RIPE::AS-EXAMPLE RADB:AS-EXAMPLE")
        self.assertEqual(["AS-EXAMPLE"], result)

        result = FILTER_DICT["strip_irr_sources"]("AS-PLAIN")
        self.assertEqual(["AS-PLAIN"], result)

        with self.assertRaises(ValueError):
            FILTER_DICT["strip_irr_sources"](12345)

    def test_as_ascii(self):
        self.assertEqual("Tele_a_ciu", FILTER_DICT["as_ascii"]("Téle_à_çiu"))
        self.assertIs(FILTER_DICT["as_ascii"], FILTER_DICT["safe_string"])

    def test_quote(self):
        self.assertEqual('"example"', FILTER_DICT["quote"]("example"))
        self.assertEqual("||example||", FILTER_DICT["quote"]("example", "||"))
        self.assertEqual('"12345"', FILTER_DICT["quote"](12345))
        for i in (None, "", [], {}):
            self.assertEqual("", FILTER_DICT["quote"](i))

    def test_config_string(self):
        self.assertEqual("UAB CGATES", FILTER_DICT["config_string"]('UAB "CGATES"'))
        self.assertEqual("ab", FILTER_DICT["config_string"]("a'\\*\n\r\t\v\f\x00\x1b\x7f\x85\u2028\u2029b"))
        self.assertEqual("Téle_à_çiu", FILTER_DICT["config_string"]("Téle_à_çiu"))
        self.assertEqual("12345", FILTER_DICT["config_string"](12345))
        self.assertEqual("", FILTER_DICT["config_string"](None))
        self.assertEqual("my pass", FILTER_DICT["config_string"]("my pass", strict=True))
        with self.assertRaises(ValueError):
            FILTER_DICT["config_string"]('my"pass', strict=True)

    def test_tags(self):
        self.assertEqual(3, FILTER_DICT["tags"](self.a_s).count())
        self.assertEqual(0, FILTER_DICT["tags"](self.ixp).count())

    def test_has_tag(self):
        self.assertEqual(True, FILTER_DICT["has_tag"](self.a_s, "tag-1"))
        self.assertEqual(True, FILTER_DICT["has_tag"](self.a_s, "Tag 1"))
        self.assertEqual(False, FILTER_DICT["has_tag"](self.router, "tag-1"))
        self.assertEqual(False, FILTER_DICT["has_tag"](self.router, "Tag 1"))

    def test_has_not_tag(self):
        self.assertEqual(False, FILTER_DICT["has_not_tag"](self.a_s, "tag-1"))
        self.assertEqual(False, FILTER_DICT["has_not_tag"](self.a_s, "Tag 1"))
        self.assertEqual(True, FILTER_DICT["has_not_tag"](self.router, "tag-1"))
        self.assertEqual(True, FILTER_DICT["has_not_tag"](self.router, "Tag 1"))

    def test_include_template_extension(self):
        Configuration.objects.create(name="test", template="this is a test")
        main = Configuration.objects.create(
            name="main",
            template="{% include_configuration 'test' %} - {% include 'configuration::test' %}",
        )
        self.assertEqual("this is a test - this is a test", main.render({}))

        Email.objects.create(name="test", subject="test", template="this is a test")
        main = Email.objects.create(
            name="main",
            subject="main",
            template="{% include_email 'test' %} - {% include 'email::test' %}",
        )
        self.assertEqual(("main", "this is a test - this is a test"), main.render({}))

        content_type = ContentType.objects.get_for_model(AutonomousSystem)
        ExportTemplate.objects.create(name="test", content_type=content_type, template="this is a test")
        main = ExportTemplate.objects.create(
            name="main",
            content_type=content_type,
            template="{% include_exporttemplate 'test' %} - {% include 'exporttemplate::test' %}",
        )
        self.assertEqual("this is a test - this is a test", main.render())

    def test_import_template_extension(self):
        macro_body = "{% macro test_macro() %}macro works{% endmacro %}"

        Configuration.objects.create(name="macros", template=macro_body)
        main = Configuration.objects.create(
            name="import_test",
            template="{% import_configuration 'macros' as m %}{{ m.test_macro() }}",
        )
        self.assertEqual("macro works", main.render({}))

        Email.objects.create(name="macros", subject="macros", template=macro_body)
        main = Email.objects.create(
            name="import_test",
            subject="import_test",
            template="{% import_email 'macros' as m %}{{ m.test_macro() }}",
        )
        self.assertEqual(("import_test", "macro works"), main.render({}))

        content_type = ContentType.objects.get_for_model(AutonomousSystem)
        ExportTemplate.objects.create(name="macros", content_type=content_type, template=macro_body)
        main = ExportTemplate.objects.create(
            name="import_test",
            content_type=content_type,
            template="{% import_exporttemplate 'macros' as m %}{{ m.test_macro() }}",
        )
        self.assertEqual("macro works", main.render())

    def test_from_import_template_extension(self):
        macro_body = (
            "{% macro test_macro() %}macro works{% endmacro %}{% macro other_macro() %}other works{% endmacro %}"
        )

        Configuration.objects.create(name="macros2", template=macro_body)
        main = Configuration.objects.create(
            name="from_test",
            template="{% from_configuration 'macros2' import test_macro %}{{ test_macro() }}",
        )
        self.assertEqual("macro works", main.render({}))

        main = Configuration.objects.create(
            name="from_alias_test",
            template="{% from_configuration 'macros2' import test_macro as t %}{{ t() }}",
        )
        self.assertEqual("macro works", main.render({}))

        main = Configuration.objects.create(
            name="from_multi_test",
            template="{% from_configuration 'macros2' import test_macro, other_macro %}{{ test_macro() }} {{ other_macro() }}",
        )
        self.assertEqual("macro works other works", main.render({}))

        Email.objects.create(name="macros2", subject="macros2", template=macro_body)
        main = Email.objects.create(
            name="from_test",
            subject="from_test",
            template="{% from_email 'macros2' import test_macro %}{{ test_macro() }}",
        )
        self.assertEqual(("from_test", "macro works"), main.render({}))

        content_type = ContentType.objects.get_for_model(AutonomousSystem)
        ExportTemplate.objects.create(name="macros2", content_type=content_type, template=macro_body)
        main = ExportTemplate.objects.create(
            name="from_test",
            content_type=content_type,
            template="{% from_exporttemplate 'macros2' import test_macro %}{{ test_macro() }}",
        )
        self.assertEqual("macro works", main.render())

    def test_context_has_key(self):
        self.assertEqual(True, FILTER_DICT["context_has_key"](self.router, "foo"))
        self.assertEqual(False, FILTER_DICT["context_has_key"](self.router, "bar"))

        self.assertEqual(True, FILTER_DICT["context_has_key"](self.router, "inside", recursive=True))
        self.assertEqual(
            False,
            FILTER_DICT["context_has_key"](self.router, "inside", recursive=False),
        )

    def test_context_has_not_key(self):
        self.assertEqual(False, FILTER_DICT["context_has_not_key"](self.router, "foo"))
        self.assertEqual(True, FILTER_DICT["context_has_not_key"](self.router, "bar"))
        self.assertEqual(
            False,
            FILTER_DICT["context_has_not_key"](self.router, "inside", recursive=True),
        )
        self.assertEqual(
            True,
            FILTER_DICT["context_has_not_key"](self.router, "inside", recursive=False),
        )

    def test_context_get_key(self):
        self.assertEqual("bar", FILTER_DICT["context_get_key"](self.router, "foo"))
        self.assertEqual(None, FILTER_DICT["context_get_key"](self.router, "bar"))
        self.assertEqual(
            "nope",
            FILTER_DICT["context_get_key"](self.router, "inside", default="nope", recursive=False),
        )
        self.assertEqual(
            True,
            FILTER_DICT["context_get_key"](self.router, "inside", default="nope", recursive=True),
        )

    def test_as_json(self):
        data = {"foo": "bar"}
        self.assertDictEqual(data, json.loads(FILTER_DICT["as_json"](data)))
        data = 1
        self.assertEqual(data, json.loads(FILTER_DICT["as_json"](data)))
        data = RoutingPolicy.objects.all()
        self.assertIsInstance(json.loads(FILTER_DICT["as_json"](data)), list)
        data = RoutingPolicy.objects.first()
        self.assertIsInstance(json.loads(FILTER_DICT["as_json"](data)), dict)

    def test_as_yaml(self):
        data = {"foo": "bar"}
        self.assertDictEqual(data, yaml.safe_load(FILTER_DICT["as_yaml"](data)))
        data = 1
        self.assertEqual(data, yaml.safe_load(FILTER_DICT["as_yaml"](data)))
        data = RoutingPolicy.objects.all()
        loaded = yaml.safe_load(FILTER_DICT["as_yaml"](data))
        self.assertIsInstance(loaded, list)
        self.assertEqual(sorted(p.slug for p in data), sorted(i["slug"] for i in loaded))
        data = RoutingPolicy.objects.get(slug="reject-all")
        loaded = yaml.safe_load(FILTER_DICT["as_yaml"](data))
        self.assertIsInstance(loaded, dict)
        self.assertEqual("reject-all", loaded["slug"])
        self.assertEqual("Reject All", loaded["name"])

        # YAML specific options
        self.assertEqual("a: 1\nb: 2\n", FILTER_DICT["as_yaml"]({"b": 2, "a": 1}))
        self.assertEqual("b: 2\na: 1\n", FILTER_DICT["as_yaml"]({"b": 2, "a": 1}, sort_keys=False))
        self.assertEqual("a:\n    b: 1\n", FILTER_DICT["as_yaml"]({"a": {"b": 1}}, indent=4))

    def test_indent(self):
        data = "a\nb\nc"
        self.assertEqual("  a\n  b\n  c", FILTER_DICT["indent"](data, 2))
        data = "  a\n  b\n  c"
        self.assertEqual("  a\n  b\n  c", FILTER_DICT["indent"](data, 2, reset=True))
        data = "a\nb\nc"
        self.assertEqual("\ta\n\tb\n\tc", FILTER_DICT["indent"](data, 1, chars="\t"))

    def test_routing_policies(self):
        expected = {
            "accept-all",
            "export-supernets",
            "import-known-prefixes",
            "export-deaggregated-v4",
            "export-deaggregated-v6",
            "reject-all",
        }
        policies = FILTER_DICT["routing_policies"](self.router)
        self.assertEqual(expected, {p.slug for p in policies})

        policy_slugs = FILTER_DICT["routing_policies"](self.router, field="slug")
        self.assertEqual(expected, set(policy_slugs))

        ipv6_policies = FILTER_DICT["routing_policies"](self.router, family=6)
        ipv6_slugs = {p.slug for p in ipv6_policies}
        self.assertIn("export-deaggregated-v6", ipv6_slugs)
        self.assertIn("accept-all", ipv6_slugs)
        self.assertNotIn("export-deaggregated-v4", ipv6_slugs)

        ipv6_slugs = set(FILTER_DICT["routing_policies"](self.router, field="slug", family=6))
        self.assertIn("export-deaggregated-v6", ipv6_slugs)
        self.assertIn("accept-all", ipv6_slugs)
        self.assertNotIn("export-deaggregated-v4", ipv6_slugs)

    def test_relationships(self):
        relationships = FILTER_DICT["relationships"](self.a_s)
        self.assertEqual(1, relationships.count())
        self.assertIn(self.relationship_customer, relationships)
        self.assertNotIn(self.relationship_peer, relationships)

        relationships_filtered = FILTER_DICT["relationships"](self.a_s, local_autonomous_system=self.local_as)
        self.assertEqual(1, relationships_filtered.count())
        self.assertIn(self.relationship_customer, relationships_filtered)

        other_as = AutonomousSystem.objects.get(asn=64500)
        relationships_other = FILTER_DICT["relationships"](self.a_s, local_autonomous_system=other_as)
        self.assertEqual(0, relationships_other.count())

        with self.assertRaises(ValueError):
            FILTER_DICT["relationships"](self.ixp_connection)

    def test_encrypt_password(self):
        password = "mypassword"

        # Arista Type 7 with a key: encrypts and is decryptable with the same key
        arista_platform = Platform.objects.get(slug="arista-eos")
        arista_router = Router.objects.create(
            name="arista-router",
            hostname="arista.example.com",
            platform=arista_platform,
        )
        key = "peer-group-v4"
        encrypted = FILTER_DICT["encrypt_password"](password, arista_router, key)
        self.assertNotEqual(password, encrypted)
        self.assertEqual(password, arista_platform.decrypt_password(encrypted, key=key))

        # Cisco Type 7: works (key is ignored by the cipher)
        cisco_platform = Platform.objects.get(slug="cisco-ios")
        cisco_router = Router.objects.create(
            name="cisco-router",
            hostname="cisco.example.com",
            platform=cisco_platform,
        )
        encrypted = FILTER_DICT["encrypt_password"](password, cisco_router, key)
        self.assertNotEqual(password, encrypted)
        self.assertEqual(password, cisco_platform.decrypt_password(encrypted))

        # Juniper Type 9: encrypts and is decryptable (even without a key)
        juniper_platform = Platform.objects.get(slug="juniper-junos")
        juniper_router = Router.objects.create(
            name="juniper-router",
            hostname="juniper.example.com",
            platform=juniper_platform,
        )
        key = "100.64.1.1"
        encrypted = FILTER_DICT["encrypt_password"](password, juniper_router)
        self.assertNotEqual(password, encrypted)
        self.assertEqual(password, juniper_platform.decrypt_password(encrypted))

        # Router with no platform: returns password unchanged
        no_platform_router = Router.objects.create(
            name="no-platform-router",
            hostname="noplatform.example.com",
        )
        self.assertEqual(
            password,
            FILTER_DICT["encrypt_password"](password, no_platform_router),
        )

        # Platform with no algorithm: returns password unchanged
        no_algo_platform = Platform.objects.create(name="Generic", slug="generic", password_algorithm="")
        no_algo_router = Router.objects.create(
            name="generic-router",
            hostname="generic.example.com",
            platform=no_algo_platform,
        )
        self.assertEqual(
            password,
            FILTER_DICT["encrypt_password"](password, no_algo_router),
        )


class Jinja2FilterEdgeCaseTestCase(TestCase):
    """
    How some filters handle awkward input.
    """

    def test_quote_embedded_quote_char(self):
        # quote() does not escape the quote character when it appears in the value
        # (documented in docs/templating/jinja2/filters.md)
        self.assertEqual('"a"b"', FILTER_DICT["quote"]('a"b'))
        self.assertEqual("'it's'", FILTER_DICT["quote"]("it's", "'"))

    def test_unique_items_list(self):
        # unique_items() on a list keeps the first item for each field value, in
        # order, and skips items without the field
        policies = [
            RoutingPolicy(name="A", slug="a", weight=1),
            RoutingPolicy(name="B", slug="b", weight=1),
            Tag(name="No weight", slug="no-weight"),
            RoutingPolicy(name="C", slug="c", weight=2),
        ]
        self.assertEqual(
            [policies[0], policies[3]],
            FILTER_DICT["unique_items"](policies, "weight"),
        )
        self.assertEqual([], FILTER_DICT["unique_items"]([], "weight"))
        with self.assertRaises(ValueError):
            FILTER_DICT["unique_items"](12345, "weight")


class Jinja2FilterPeeringDBTestCase(PeeringServicesTestMixin, TestCase):
    """
    Filters that rely on PeeringDB records. In the mixin, `affiliated_network` and
    `peer_network` share one IXLAN and one facility, and `affiliated_as` is the
    local AS of the IXP linked to that IXLAN.
    """

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.peer_as = AutonomousSystem.objects.create(asn=cls.peer_network.asn, name="Peer AS")
        cls.peer_netixlan = NetworkIXLan.objects.get(net=cls.peer_network)
        cls.router = Router.objects.create(name="bfd-router", hostname="bfd.example.com")
        cls.bfd = BFD.objects.create(
            name="Default",
            slug="default",
            minimum_transmit_interval=300,
            minimum_receive_interval=300,
            detection_multiplier=3,
        )

    def add_peer_sessions(self, **kwargs):
        for address in ("192.0.2.1", "2001:db8::1"):
            InternetExchangePeeringSession.objects.create(
                autonomous_system=self.peer_as, ixp_connection=self.connection, ip_address=address, **kwargs
            )

    def test_ixps(self):
        self.assertEqual([], list(FILTER_DICT["ixps"](self.peer_as, self.affiliated_as)))
        self.add_peer_sessions()
        self.assertEqual([self.ix], list(FILTER_DICT["ixps"](self.peer_as, self.affiliated_as)))
        self.assertEqual([], list(FILTER_DICT["ixps"](self.affiliated_as, self.peer_as)))

    def test_shared_ixps(self):
        # The first call is the documented usage: autonomous_system | shared_ixps(local_as)
        self.assertEqual([self.ix], list(FILTER_DICT["shared_ixps"](self.peer_as, self.affiliated_as)))
        self.assertEqual([self.ix], list(FILTER_DICT["shared_ixps"](self.affiliated_as, self.peer_network)))
        self.assertEqual([self.ix], list(FILTER_DICT["shared_ixps"](self.peer_network, self.affiliated_as)))
        # With two autonomous systems, only IXPs whose local AS is `other` are returned
        self.assertEqual([], list(FILTER_DICT["shared_ixps"](self.affiliated_as, self.peer_as)))
        with self.assertRaises(ValueError):
            FILTER_DICT["shared_ixps"](self.peer_network, self.affiliated_network)

    def test_shared_facilities(self):
        for value, other in (
            (self.affiliated_as, self.peer_as),
            (self.affiliated_network, self.peer_network),
            (self.peer_as, self.affiliated_network),
        ):
            with self.subTest(value=value, other=other):
                self.assertEqual([self.facility], list(FILTER_DICT["shared_facilities"](value, other)))
        for value, other in (("AS65000", self.peer_as), (self.peer_as, "AS65000")):
            with self.subTest(value=value, other=other), self.assertRaises(ValueError):
                FILTER_DICT["shared_facilities"](value, other)

    def test_missing_sessions(self):
        self.assertEqual([self.peer_netixlan], list(FILTER_DICT["missing_sessions"](self.peer_as, self.affiliated_as)))
        self.assertEqual(
            [self.peer_netixlan], list(FILTER_DICT["missing_sessions"](self.peer_as, self.affiliated_as, self.ix))
        )
        self.add_peer_sessions()
        self.assertEqual([], list(FILTER_DICT["missing_sessions"](self.peer_as, self.affiliated_as)))
        for value, other in (("AS65000", self.peer_network), (self.peer_network, "AS65000")):
            with self.subTest(value=value, other=other), self.assertRaises(ValueError):
                FILTER_DICT["missing_sessions"](value, other)

    def test_bfds(self):
        self.connection.router = self.router
        self.connection.save()
        self.assertEqual([], list(FILTER_DICT["bfds"](self.router)))
        self.add_peer_sessions(bfd=self.bfd)
        # Two sessions use the same BFD, it is returned once
        self.assertEqual([self.bfd], list(FILTER_DICT["bfds"](self.router)))
        with self.assertRaises(ValueError):
            FILTER_DICT["bfds"](self.connection)

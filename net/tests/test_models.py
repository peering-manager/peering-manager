from django.core.exceptions import ValidationError
from django.test import TestCase

from devices.enums import DeviceStatus
from devices.models import Router
from peering.models import AutonomousSystem, InternetExchange

from ..enums import *
from ..models import *


class BFDTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.bfd = BFD(
            name="Default",
            slug="default",
            description="Default timers and detection",
            minimum_transmit_interval=300,
            minimum_receive_interval=300,
            detection_multiplier=3,
            hold_time=0,
        )

    def test__str__(self):
        self.assertEqual(self.bfd.name, str(self.bfd))


class ConnectionTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        local_autonomous_system = AutonomousSystem.objects.create(asn=201281, name="Guillaume Mazoyer", affiliated=True)
        internet_exchange_point = InternetExchange.objects.create(
            name="Test", slug="test", local_autonomous_system=local_autonomous_system
        )
        router = Router.objects.create(
            name="Test",
            hostname="test.example.com",
            status=DeviceStatus.ENABLED,
            local_autonomous_system=local_autonomous_system,
        )
        cls.connection = Connection(
            status=ConnectionStatus.ENABLED,
            vlan=2001,
            ipv6_address="2001:db8:10::1",
            internet_exchange_point=internet_exchange_point,
            router=router,
        )

    def test_linked_to_peeringdb(self):
        self.assertFalse(self.connection.linked_to_peeringdb)

    def test_link_to_peeringdb(self):
        self.assertIsNone(self.connection.link_to_peeringdb())

    def test_mac_address(self):
        for mac_address in ("00:1b:77:49:54:fd", "7D-54-E0-B5-20-17", "790e.0091.9c97"):
            self.connection.mac_address = mac_address
            self.connection.clean_fields()

        self.connection.mac_address = "not-a-mac"
        with self.assertRaises(ValidationError):
            self.connection.clean_fields()

    def test__str__(self):
        self.assertEqual("Test on Test", str(self.connection))
        self.connection.router = None
        self.connection.interface = ""
        self.connection.save()
        self.assertEqual("Test", str(self.connection))
        self.connection.internet_exchange_point = None
        self.connection.save()
        self.assertEqual(f"Connection #{self.connection.pk}", str(self.connection))

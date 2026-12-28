from unittest.mock import patch

from django import forms
from django.test import TestCase, override_settings

from extras.netbox import NetBoxError
from peering.models import AutonomousSystem

from ..enums import *
from ..forms import *
from ..models import Router


class ConfigurationTest(TestCase):
    def test_configuration_form(self):
        test = ConfigurationForm(data={"name": "Test", "template": "test_template"})
        self.assertTrue(test.is_valid())
        self.assertTrue(test.save())


class PlatformTest(TestCase):
    def test_platform_form(self):
        test = PlatformForm(data={"name": "No Bug OS", "slug": "nobugos"})
        self.assertTrue(test.is_valid())
        self.assertTrue(test.save())


class RouterTest(TestCase):
    def test_router_form(self):
        test = RouterForm(
            data={
                "netbox_device_id": 0,
                "name": "test",
                "hostname": "test.example.com",
                "status": DeviceStatus.ENABLED,
                "local_autonomous_system": AutonomousSystem.objects.create(
                    asn=64501,
                    name="Autonomous System 1",
                    irr_as_set="AS-SET-1",
                    ipv6_max_prefixes=1,
                    ipv4_max_prefixes=0,
                    affiliated=True,
                ).pk,
            }
        )
        self.assertTrue(test.is_valid())
        self.assertTrue(test.save())


@override_settings(NETBOX_API="http://netbox.example.net", NETBOX_URL="http://netbox.example.net")
class RouterNetBoxDeviceTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.local_as = AutonomousSystem.objects.create(
            asn=64501,
            name="Autonomous System 1",
            irr_as_set="AS-SET-1",
            ipv6_max_prefixes=1,
            ipv4_max_prefixes=0,
            affiliated=True,
        )

    def _data(self, **kwargs):
        return {
            "name": "test",
            "hostname": "test.example.com",
            "status": DeviceStatus.ENABLED,
            "local_autonomous_system": self.local_as.pk,
            **kwargs,
        }

    @patch("devices.forms.NetBox.get_device_choices", return_value=[(1, "edge01")])
    def test_choices(self, *_):
        self.assertEqual([(0, "---------"), ("1", "edge01")], RouterForm().fields["netbox_device_id"].choices)

        form = RouterForm(data=self._data(netbox_device_id="1"))
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(1, form.save().netbox_device_id)

    @patch("devices.forms.NetBox.get_device_choices", return_value=[])
    def test_no_device_selected(self, *_):
        form = RouterForm(data=self._data(netbox_device_id="0"))
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(0, form.save().netbox_device_id)

    @patch("devices.forms.NetBox.get_device_choices", return_value=[])
    def test_linked_device_no_longer_listed(self, *_):
        router = Router.objects.create(name="test", hostname="test.example.com", netbox_device_id=5)

        form = RouterForm(data=self._data(netbox_device_id="5"), instance=router)
        self.assertIn(("5", "5"), form.fields["netbox_device_id"].choices)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(5, form.save().netbox_device_id)

    @patch("devices.forms.NetBox.get_device_choices", side_effect=NetBoxError("unreachable"))
    def test_netbox_unavailable(self, *_):
        router = Router.objects.create(name="test", hostname="test.example.com", netbox_device_id=5)

        form = RouterForm(data=self._data(netbox_device_id=5), instance=router)
        self.assertIsInstance(form.fields["netbox_device_id"], forms.IntegerField)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(5, form.save().netbox_device_id)

from unittest.mock import patch

import pynetbox
import requests
from django.test import TestCase, override_settings

from utils.testing import MockedResponse

from ..netbox import NetBox, NetBoxError


class MockedGenerator:
    def __init__(self, data):
        self._data = data

    def __len__(self):
        return len(self._data)

    def __iter__(self):
        return iter(self._data)

    def __next__(self):
        return self._data


class NetBoxTestCase(TestCase):
    def setUp(self):
        super().setUp()

        self.netbox = NetBox()
        self.netbox.api = pynetbox.api("http://netbox.example.net", token="test")

    @patch(
        "requests.sessions.Session.get",
        return_value=MockedResponse(fixture="extras/tests/fixtures/netbox/devices.json"),
    )
    def test_get_devices(self, *_):
        devices = self.netbox.get_devices()

        self.assertEqual(2, len(devices))
        self.assertEqual("router01.example.net", next(devices).name)
        self.assertEqual("router02.example.net", next(devices).name)

    @patch(
        "requests.sessions.Session.get",
        return_value=MockedResponse(fixture="extras/tests/fixtures/netbox/devices.json"),
    )
    def test_get_device_choices(self, *_):
        names = [name for _, name in self.netbox.get_device_choices()]

        self.assertEqual(["router01.example.net", "router02.example.net"], names)

    @patch("requests.sessions.Session.get", side_effect=requests.ConnectionError("refused"))
    def test_unreachable(self, *_):
        with self.assertRaisesRegex(NetBoxError, "refused"):
            self.netbox.get_device_choices()

    @override_settings(NETBOX_URL="http://netbox.example.net", NETBOX_API_TIMEOUT=3)
    def test_timeout(self):
        self.assertEqual(3, NetBox().api.http_session.timeout)

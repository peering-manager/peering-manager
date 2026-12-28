import copy
import json
from pathlib import Path

from django.test import override_settings
from django.urls import reverse
from rest_framework import status

from peering.models import AutonomousSystem
from utils.testing import APITestCase, APIViewTestCases

from ..enums import *
from ..models import *


class AppTest(APITestCase):
    def test_root(self):
        response = self.client.get(reverse("devices-api:api-root"), **self.header)
        self.assertEqual(response.status_code, status.HTTP_200_OK)


class ConfigurationTest(APIViewTestCases.View):
    model = Configuration
    brief_fields = ["id", "url", "display_url", "display", "name"]
    create_data = [
        {"name": "Test1", "template": "test1_template"},
        {"name": "Test2", "template": "test2_template"},
        {"name": "Test3", "template": "test3_template"},
    ]
    bulk_update_data = {"template": "{{ router.hostname }}"}

    @classmethod
    def setUpTestData(cls):
        Configuration.objects.bulk_create(
            [
                Configuration(name="Example 1", template="example_1"),
                Configuration(name="Example 2", template="example_2"),
                Configuration(name="Example 3", template="example_3"),
            ]
        )


class PlatformTest(APIViewTestCases.View):
    model = Platform
    query_fields = ["id", "url", "display"]
    brief_fields = ["id", "url", "display", "name", "slug"]
    create_data = [
        {"name": "Test OS", "slug": "test-os"},
        {"name": "Bugs OS", "slug": "bugsos", "description": "Nice try one..."},
    ]
    bulk_update_data = {"description": "Favourite vendor"}

    @classmethod
    def setUpTestData(cls):
        Platform.objects.create(name="No Bugs OS", slug="nobugsos")


class RouterTest(APIViewTestCases.View):
    model = Router
    brief_fields = ["id", "url", "display_url", "display", "name", "hostname"]
    bulk_update_data = {"status": DeviceStatus.MAINTENANCE}

    @classmethod
    def setUpTestData(cls):
        cls.local_autonomous_system = AutonomousSystem.objects.create(
            asn=201281, name="Guillaume Mazoyer", affiliated=True
        )
        cls.platform = Platform.objects.create(name="No Bugs OS", slug="nobugsos")
        cls.template = Configuration.objects.create(name="Test", template="Nothing useful")
        Router.objects.bulk_create(
            [
                Router(
                    name="Example 1",
                    hostname="1.example.com",
                    status=DeviceStatus.ENABLED,
                    configuration_template=cls.template,
                    local_autonomous_system=cls.local_autonomous_system,
                ),
                Router(
                    name="Example 2",
                    hostname="2.example.com",
                    status=DeviceStatus.ENABLED,
                    configuration_template=cls.template,
                    local_autonomous_system=cls.local_autonomous_system,
                ),
                Router(
                    name="Example 3",
                    hostname="3.example.com",
                    status=DeviceStatus.ENABLED,
                    configuration_template=cls.template,
                    local_autonomous_system=cls.local_autonomous_system,
                ),
            ]
        )
        cls.router = Router.objects.get(hostname="1.example.com")
        cls.create_data = [
            {
                "name": "Test 1",
                "hostname": "test1.example.com",
                "status": DeviceStatus.ENABLED,
                "configuration_template": cls.template.pk,
                "local_autonomous_system": cls.local_autonomous_system.pk,
                "platform": cls.platform.pk,
            },
            {
                "name": "Test 2",
                "hostname": "test2.example.com",
                "status": DeviceStatus.MAINTENANCE,
                "configuration_template": cls.template.pk,
                "local_autonomous_system": cls.local_autonomous_system.pk,
                "platform": cls.platform.pk,
            },
            {
                "name": "Test 3",
                "hostname": "test3.example.com",
                "status": DeviceStatus.DISABLED,
                "configuration_template": cls.template.pk,
                "local_autonomous_system": cls.local_autonomous_system.pk,
                "platform": cls.platform.pk,
            },
        ]

    def test_configuration(self):
        url = reverse("devices-api:router-configuration", kwargs={"pk": self.router.pk})
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_202_ACCEPTED)

    def test_poll_bgp_sessions(self):
        url = reverse("devices-api:router-poll-bgp-sessions", kwargs={"pk": self.router.pk})
        response = self.client.post(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_202_ACCEPTED)

    def test_test_napalm_connection(self):
        url = reverse("devices-api:router-test-napalm-connection", kwargs={"pk": self.router.pk})
        response = self.client.get(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_202_ACCEPTED)

    def test_update_from_netbox(self):
        url = reverse("devices-api:router-update-from-netbox")
        response = self.client.post(url, **self.header)
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        response = self.client.post(url, **self.header, data={"event": "created"}, format="json")
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        response = self.client.post(url, **self.header, data={"data": {}}, format="json")
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

        data = {
            "event": "created",
            "data": {
                "id": 1,
                "url": "/api/dcim/devices/1/",
                "display": "router.example.net",
                "name": "router.example.net",
                "device_role": {
                    "id": 7,
                    "url": "/api/dcim/device-roles/7/",
                    "display": "Router",
                    "name": "Router",
                    "slug": "router",
                },
                "platform": {
                    "id": 9,
                    "url": "/api/dcim/platforms/9/",
                    "display": "Malfunctioning OS",
                    "name": "Malfunctioning OS",
                    "slug": "malfunctioning-os",
                },
                "status": {"value": "active", "label": "Active"},
                "local_context_data": None,
                "tags": [],
            },
        }
        response = self.client.post(url, **self.header, data=data, format="json")
        self.assertHttpStatus(response, status.HTTP_501_NOT_IMPLEMENTED)

        data = {
            "event": "created",
            "data": {
                "id": 1,
                "url": "/api/dcim/devices/1/",
                "display": "router.example.net",
                "name": "router.example.net",
                "device_role": {
                    "id": 7,
                    "url": "/api/dcim/device-roles/7/",
                    "display": "Router",
                    "name": "Router",
                    "slug": "router",
                },
                "platform": {
                    "id": 3,
                    "url": "/api/dcim/platforms/3/",
                    "display": "Juniper Junos",
                    "name": "Juniper Junos",
                    "slug": "juniper-junos",
                },
                "status": {"value": "active", "label": "Active"},
                "local_context_data": None,
                "tags": [],
            },
        }
        response = self.client.post(url, **self.header, data=data, format="json")
        self.assertHttpStatus(response, status.HTTP_201_CREATED)
        self.assertEqual(Router.objects.get(netbox_device_id=1).status, "enabled")

        data = {
            "event": "updated",
            "data": {
                "id": 1,
                "url": "/api/dcim/devices/1/",
                "display": "router.example.net",
                "name": "router.example.net",
                "device_role": {
                    "id": 7,
                    "url": "/api/dcim/device-roles/7/",
                    "display": "Router",
                    "name": "Router",
                    "slug": "router",
                },
                "platform": {
                    "id": 3,
                    "url": "/api/dcim/platforms/3/",
                    "display": "Juniper Junos",
                    "name": "Juniper Junos",
                    "slug": "juniper-junos",
                },
                "status": {"value": "offline", "label": "Offline"},
                "local_context_data": None,
                "tags": [],
            },
        }
        response = self.client.post(url, **self.header, data=data, format="json")
        self.assertHttpStatus(response, status.HTTP_200_OK)
        self.assertEqual(Router.objects.get(netbox_device_id=1).status, "disabled")

        data = {
            "event": "deleted",
            "data": {
                "id": 1,
                "url": "/api/dcim/devices/1/",
                "display": "router.example.net",
                "name": "router.example.net",
                "device_role": {
                    "id": 7,
                    "url": "/api/dcim/device-roles/7/",
                    "display": "Router",
                    "name": "Router",
                    "slug": "router",
                },
                "platform": {
                    "id": 3,
                    "url": "/api/dcim/platforms/3/",
                    "display": "Juniper Junos",
                    "name": "Juniper Junos",
                    "slug": "juniper-junos",
                },
                "status": {"value": "offline", "label": "Offline"},
                "local_context_data": None,
                "tags": [],
            },
        }
        response = self.client.post(url, **self.header, data=data, format="json")
        self.assertHttpStatus(response, status.HTTP_200_OK)
        with self.assertRaises(Router.DoesNotExist):
            Router.objects.get(netbox_device_id=1)


class UpdateFromNetBoxTest(APITestCase):
    """
    The webhook is a body sent by NetBox 4.7, see `docs/integrations/netbox.md`.
    """

    device_id = 4

    @classmethod
    def setUpTestData(cls):
        cls.platform = Platform.objects.get(name="Juniper Junos")
        cls.webhook = json.loads(Path("extras/tests/fixtures/netbox/device_webhook.json").read_text())

    def setUp(self):
        super().setUp()
        self.user.is_superuser = True
        self.user.save()
        self.url = reverse("devices-api:router-update-from-netbox")

    def _post(self, event="created", object_type="dcim.device", **data):
        body = copy.deepcopy(self.webhook)
        body["event"] = event
        body["object_type"] = object_type
        body["data"].update(data)
        return self.client.post(self.url, **self.header, data=body, format="json")

    def test_created(self):
        self.assertHttpStatus(self._post(), status.HTTP_201_CREATED)

        router = Router.objects.get(netbox_device_id=self.device_id)
        self.assertEqual("nb-hook-a.example.net", router.name)
        self.assertEqual(self.platform, router.platform)
        self.assertEqual(DeviceStatus.ENABLED, router.status)
        self.assertEqual({"from": "netbox"}, router.local_context_data)

    def test_created_without_platform(self):
        self.assertHttpStatus(self._post(platform=None), status.HTTP_201_CREATED)
        self.assertIsNone(Router.objects.get(netbox_device_id=self.device_id).platform)

    def test_device_role_is_still_accepted(self):
        body = copy.deepcopy(self.webhook)
        body["data"]["device_role"] = body["data"].pop("role")
        response = self.client.post(self.url, **self.header, data=body, format="json")
        self.assertHttpStatus(response, status.HTTP_201_CREATED)

    def test_no_role(self):
        body = copy.deepcopy(self.webhook)
        del body["data"]["role"]
        response = self.client.post(self.url, **self.header, data=body, format="json")
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

    def test_other_object_type(self):
        self.assertHttpStatus(self._post(object_type="virtualization.virtualmachine"), status.HTTP_400_BAD_REQUEST)
        self.assertFalse(Router.objects.exists())

    def test_other_model_from_older_netbox(self):
        body = copy.deepcopy(self.webhook)
        del body["object_type"]
        body["model"] = "virtualmachine"
        response = self.client.post(self.url, **self.header, data=body, format="json")
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(Router.objects.exists())

    def test_body_without_object_type(self):
        body = copy.deepcopy(self.webhook)
        del body["object_type"]
        response = self.client.post(self.url, **self.header, data=body, format="json")
        self.assertHttpStatus(response, status.HTTP_201_CREATED)

    def test_name_used_by_unrelated_router(self):
        Router.objects.create(name="nb-hook-a.example.net", hostname="nb-hook-a.example.net")

        self.assertHttpStatus(self._post(), status.HTTP_409_CONFLICT)
        self.assertFalse(Router.objects.filter(netbox_device_id=self.device_id).exists())

    @override_settings(NETBOX_TAGS={"peering", "unknown"})
    def test_matching_tag(self):
        self.assertHttpStatus(self._post(), status.HTTP_201_CREATED)

    @override_settings(NETBOX_TAGS={"unknown"})
    def test_no_matching_tag(self):
        self.assertHttpStatus(self._post(), status.HTTP_400_BAD_REQUEST)
        self.assertFalse(Router.objects.exists())

    @override_settings(NETBOX_TAGS={"peering"})
    def test_no_tags_in_body(self):
        body = copy.deepcopy(self.webhook)
        del body["data"]["tags"]
        response = self.client.post(self.url, **self.header, data=body, format="json")
        self.assertHttpStatus(response, status.HTTP_400_BAD_REQUEST)

    def test_role_not_in_scope(self):
        role = {"slug": "switch"}
        self.assertHttpStatus(self._post(role=role), status.HTTP_400_BAD_REQUEST)

    def test_updated(self):
        self._post()

        self.assertHttpStatus(self._post(event="updated", status={"value": "offline"}), status.HTTP_200_OK)
        self.assertEqual(DeviceStatus.DISABLED, Router.objects.get(netbox_device_id=self.device_id).status)

    def test_updated_keeps_maintenance(self):
        self._post()
        router = Router.objects.get(netbox_device_id=self.device_id)
        router.status = DeviceStatus.MAINTENANCE
        router.save()

        self.assertHttpStatus(self._post(event="updated", platform=None), status.HTTP_200_OK)
        router.refresh_from_db()
        self.assertEqual(DeviceStatus.MAINTENANCE, router.status)
        self.assertIsNone(router.platform)

    def test_deleted(self):
        self._post()

        self.assertHttpStatus(self._post(event="deleted"), status.HTTP_200_OK)
        self.assertFalse(Router.objects.exists())

    def test_deleted_router_with_tags(self):
        self._post()
        Router.objects.get(netbox_device_id=self.device_id).tags.add("tag")

        self.assertHttpStatus(self._post(event="deleted"), status.HTTP_200_OK)
        self.assertFalse(Router.objects.exists())

    def test_deleted_unknown_device(self):
        self.assertHttpStatus(self._post(event="deleted"), status.HTTP_404_NOT_FOUND)

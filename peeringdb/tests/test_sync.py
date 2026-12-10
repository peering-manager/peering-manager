from datetime import UTC, datetime
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from core.context_managers import SystemRequest, change_logging
from core.models import ObjectChange
from net.models import Connection
from peering.models import AutonomousSystem
from peering.models import InternetExchange as PeeringIXP
from utils.testing import MockedResponse

from ..models import (
    Facility,
    HiddenPeer,
    InternetExchange,
    IXLan,
    IXLanPrefix,
    Network,
    NetworkFacility,
    NetworkIXLan,
    Organization,
    Synchronisation,
)
from ..sync import *


def mocked_synchronisation(*args, **kwargs):
    namespace = args[0].split("/")[-1]
    if namespace in NAMESPACES:
        return MockedResponse(fixture=f"peeringdb/tests/fixtures/{namespace}.json")

    return MockedResponse(status_code=500)


class PeeringDBSyncTestCase(TestCase):
    def test_get_last_synchronisation(self):
        api = PeeringDB()

        # Test when no sync has been done
        self.assertIsNone(api.get_last_synchronisation())

        # Test of sync record with no objects
        time_of_sync = timezone.now()
        api.record_last_sync(time_of_sync, {"created": 0, "updated": 0, "deleted": 0})
        self.assertIsNone(api.get_last_synchronisation())

        # Test of sync record with one object
        time_of_sync = timezone.now()
        api.record_last_sync(time_of_sync, {"created": 1, "updated": 0, "deleted": 0})
        self.assertEqual(
            int(api.get_last_synchronisation().time.timestamp()),
            int(time_of_sync.timestamp()),
        )

    @patch("peeringdb.sync.requests.get", side_effect=mocked_synchronisation)
    def test_update_local_database(self, *_):
        sync_result = PeeringDB().update_local_database()
        self.assertEqual(24, sync_result.created)
        self.assertEqual(0, sync_result.updated)
        self.assertEqual(0, sync_result.deleted)

        # Verify _id values are properly sync'ed
        netixlan = NetworkIXLan.objects.get(pk=11709)
        self.assertEqual(220, netixlan.net_side_id)
        self.assertEqual(909, netixlan.ix_side_id)

    def test_clear_local_database(self):
        try:
            PeeringDB().clear_local_database()
        except Exception:
            self.fail("Unexpected exception raised.")

    def test_clear_local_database_removes_data(self):
        org = Organization.objects.create(name="Foo")
        ix = InternetExchange.objects.create(name="Baz", org=org)
        ixlan = IXLan.objects.create(ix=ix)
        network = Network.objects.create(asn=64500, name="Bar", org=org)
        fac = Facility.objects.create(name="Qux", org=org)
        NetworkFacility.objects.create(net=network, fac=fac)
        IXLanPrefix.objects.create(ixlan=ixlan, protocol="IPv6", prefix="2001:db8::/64")
        netixlan = NetworkIXLan.objects.create(asn=64500, speed=10000, net=network, ixlan=ixlan)
        hidden_peer = HiddenPeer.objects.create(peeringdb_network=network, peeringdb_ixlan=ixlan)
        local_as = AutonomousSystem.objects.create(asn=64501, name="Local", affiliated=True)
        ixp = PeeringIXP.objects.create(name="IXP", slug="ixp", local_autonomous_system=local_as, peeringdb_ixlan=ixlan)
        connection = Connection.objects.create(internet_exchange_point=ixp, peeringdb_netixlan=netixlan)
        Synchronisation.objects.create(time=timezone.now(), created=3, updated=0, deleted=0)
        created = (Organization, InternetExchange, IXLan, Network, Facility, NetworkFacility, IXLanPrefix, NetworkIXLan)
        for model in (*created, Synchronisation):
            self.assertTrue(model.objects.exists(), model.__name__)

        PeeringDB().clear_local_database()

        for model in (*created, Synchronisation):
            self.assertFalse(model.objects.exists(), model.__name__)
        # Local objects are unlinked from the cache, hidden peers keep the IDs
        for obj in (hidden_peer, ixp, connection):
            obj.refresh_from_db()
        self.assertIsNone(ixp.peeringdb_ixlan)
        self.assertIsNone(connection.peeringdb_netixlan)
        self.assertIsNone(hidden_peer.peeringdb_network)
        self.assertIsNone(hidden_peer.peeringdb_ixlan)
        self.assertEqual(hidden_peer.peeringdb_network_id_copy, network.pk)
        self.assertEqual(hidden_peer.peeringdb_ixlan_id_copy, ixlan.pk)


def org_data(pk, name, status="ok", updated="2021-01-01T00:00:00Z"):
    return {"id": pk, "name": name, "updated": updated, "status": status}


def peeringdb_response(*objects, generated=None):
    meta = {"generated": generated} if generated else {}
    return MockedResponse(content={"data": list(objects), "meta": meta})


class PeeringDBSyncPathsTestCase(TestCase):
    """
    Synchronises the `org` namespace from inline payloads to check how each
    object is created, updated, deleted or skipped.
    """

    def sync_org(self, response):
        with patch("peeringdb.sync.requests.get", return_value=response) as get:
            changes = PeeringDB().synchronise_objects("org", Organization)
        return changes, get

    def test_http_error_returns_no_changes(self):
        Organization.objects.create(pk=1, name="Kept")

        with self.assertLogs("peering.manager.peeringdb", level="ERROR") as logs:
            changes, get = self.sync_org(MockedResponse(status_code=500))

        self.assertEqual((0, 0, 0), changes)
        get.assert_called_once()
        self.assertEqual(1, len(logs.records))
        self.assertEqual([(1, "Kept")], list(Organization.objects.values_list("pk", "name")))

    def test_sync_without_changes_records_nothing(self):
        # No changes here because every request fails; a sync with zero
        # changes saves no `Synchronisation`, whatever the reason
        error = MockedResponse(status_code=503)
        with (
            patch("peeringdb.sync.requests.get", return_value=error) as get,
            self.assertLogs("peering.manager.peeringdb", level="ERROR"),
        ):
            self.assertIsNone(PeeringDB().update_local_database())

        self.assertEqual(len(NAMESPACES), get.call_count)
        self.assertFalse(Synchronisation.objects.exists())

    @override_settings(PEERINGDB_API="https://pdb.example.com/api/")
    def test_existing_object_is_updated(self):
        last_updated = datetime(2020, 1, 1, tzinfo=UTC)
        Organization.objects.create(pk=1, name="Old", updated=last_updated)

        changes, get = self.sync_org(peeringdb_response(org_data(1, "New")))

        self.assertEqual((0, 1, 0), changes)
        org = Organization.objects.get(pk=1)
        self.assertEqual("New", org.name)
        self.assertEqual(datetime(2021, 1, 1, tzinfo=UTC), org.updated)
        # Only changes since the latest local `updated` value are requested
        url = get.call_args.args[0]
        self.assertEqual("https://pdb.example.com/api/org", url)
        self.assertEqual({"since": int(last_updated.timestamp()), "depth": 0}, get.call_args.kwargs["params"])

    def test_object_marked_deleted_is_removed(self):
        Organization.objects.create(pk=1, name="Gone")
        Organization.objects.create(pk=2, name="Kept")

        changes, _ = self.sync_org(peeringdb_response(org_data(1, "Gone", status="deleted")))

        self.assertEqual((0, 0, 1), changes)
        self.assertEqual([2], list(Organization.objects.values_list("pk", flat=True)))

    def test_invalid_object_is_skipped(self):
        response = peeringdb_response(org_data(1, "x" * 300), org_data(2, "Valid"))

        with self.assertLogs("peering.manager.peeringdb", level="ERROR") as logs:
            changes, _ = self.sync_org(response)

        self.assertEqual((1, 0, 0), changes)
        self.assertEqual([2], list(Organization.objects.values_list("pk", flat=True)))
        self.assertEqual(1, len(logs.records))
        self.assertIn("error validating id: 1 for model: organization", logs.output[0])

    def test_second_sync_requests_changes_since_first(self):
        responses = {"org": peeringdb_response(org_data(1, "Foo"), generated=1700000000)}

        def get(url, **kwargs):
            return responses.get(url.split("/")[-1], peeringdb_response())

        with patch("peeringdb.sync.requests.get", side_effect=get) as mocked_get:
            first = PeeringDB().update_local_database()
            responses["org"] = peeringdb_response(
                org_data(1, "Bar", updated="2022-01-01T00:00:00Z"), generated=1700000100
            )
            second = PeeringDB().update_local_database()

        self.assertEqual((1, 0, 0), (first.created, first.updated, first.deleted))
        self.assertEqual(datetime.fromtimestamp(1700000000, tz=UTC), first.time)
        self.assertEqual((0, 1, 0), (second.created, second.updated, second.deleted))
        self.assertEqual(datetime.fromtimestamp(1700000100, tz=UTC), second.time)
        self.assertEqual(second, PeeringDB().get_last_synchronisation())
        self.assertEqual("Bar", Organization.objects.get(pk=1).name)

        org_params = [c.kwargs["params"] for c in mocked_get.call_args_list if c.args[0].endswith("/org")]
        since_first_sync = int(datetime(2021, 1, 1, tzinfo=UTC).timestamp())
        self.assertEqual([{"since": 0, "depth": 0}, {"since": since_first_sync, "depth": 0}], org_params)


class HiddenPeerLinkTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.org = Organization.objects.create(name="Foo")
        cls.network = Network.objects.create(asn=64500, name="Bar", org=cls.org)
        cls.ix = InternetExchange.objects.create(name="Baz", org=cls.org)
        cls.ixlan = IXLan.objects.create(ix=cls.ix)

    def test_hidden_peer_save_ids(self):
        hidden_peer = HiddenPeer.objects.create(peeringdb_network=self.network, peeringdb_ixlan=self.ixlan)

        self.assertEqual(hidden_peer.peeringdb_network_id_copy, self.network.pk)
        self.assertEqual(hidden_peer.peeringdb_ixlan_id_copy, self.ixlan.pk)

    def test_hidden_peer_link_to_peeringdb(self):
        hidden_peer = HiddenPeer.objects.create(peeringdb_network=self.network, peeringdb_ixlan=self.ixlan)

        # Simulate cache clear
        HiddenPeer.objects.filter(pk=hidden_peer.pk).update(peeringdb_network=None, peeringdb_ixlan=None)
        hidden_peer.refresh_from_db()

        self.assertIsNone(hidden_peer.peeringdb_network)
        self.assertIsNone(hidden_peer.peeringdb_ixlan)
        self.assertEqual(hidden_peer.peeringdb_network_id_copy, self.network.pk)
        self.assertEqual(hidden_peer.peeringdb_ixlan_id_copy, self.ixlan.pk)

        # The second pass finds the same records, so it must not save again
        with change_logging(SystemRequest()):
            self.assertTrue(hidden_peer.link_to_peeringdb())
            self.assertTrue(hidden_peer.link_to_peeringdb())

        self.assertEqual(hidden_peer.peeringdb_network, self.network)
        self.assertEqual(hidden_peer.peeringdb_ixlan, self.ixlan)
        change = ObjectChange.objects.get()
        self.assertIsNone(change.prechange_data["peeringdb_network"])
        self.assertEqual(change.postchange_data["peeringdb_network"], self.network.pk)

    def test_hidden_peer_link_to_peeringdb_partial_failure(self):
        hidden_peer = HiddenPeer.objects.create(peeringdb_network=self.network, peeringdb_ixlan=self.ixlan)

        HiddenPeer.objects.filter(pk=hidden_peer.pk).update(peeringdb_network=None, peeringdb_ixlan=None)
        hidden_peer.refresh_from_db()

        # Delete only the network from cache
        self.network.delete()

        result = hidden_peer.link_to_peeringdb()

        self.assertFalse(result)
        self.assertIsNone(hidden_peer.peeringdb_network)
        self.assertEqual(hidden_peer.peeringdb_ixlan, self.ixlan)


class MetaFieldSyncTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.org = Organization.objects.create(name="Foo")
        cls.ix = InternetExchange.objects.create(name="Baz", org=cls.org)
        cls.ixlan = IXLan.objects.create(ix=cls.ix)
        cls.network = Network.objects.create(id=2, asn=64501, name="Qux", org=cls.org)

    @staticmethod
    def sync(namespace, model, *objects):
        payload = {"data": list(objects), "meta": {}}
        with patch("peeringdb.sync.requests.get", return_value=MockedResponse(content=payload)):
            return PeeringDB().synchronise_objects(namespace, model)

    def network_data(self, **kwargs):
        return {"id": 1, "org_id": self.org.pk, "asn": 64500, "name": "Bar", "status": "ok", **kwargs}

    def netixlan_data(self, **kwargs):
        return {
            "id": 1,
            "net_id": self.network.pk,
            "ixlan_id": self.ixlan.pk,
            "asn": 64501,
            "ipaddr6": "2001:db8::1",
            "speed": 1000,
            "status": "ok",
            **kwargs,
        }

    def test_network_meta_is_stored(self):
        meta = {"email_status": "valid", "tags": ["a", "b"]}
        self.assertEqual((1, 0, 0), self.sync("net", Network, self.network_data(meta=meta)))
        self.assertDictEqual(meta, Network.objects.get(pk=1).meta)

    def test_network_meta_is_updated(self):
        self.sync("net", Network, self.network_data(meta={"a": 1}))
        self.assertEqual((0, 1, 0), self.sync("net", Network, self.network_data(meta={"a": 2})))
        self.assertDictEqual({"a": 2}, Network.objects.get(pk=1).meta)

    def test_network_meta_omitted(self):
        # A new object gets the default, an existing one keeps its value
        self.sync("net", Network, self.network_data())
        self.assertDictEqual({}, Network.objects.get(pk=1).meta)

        Network.objects.filter(pk=1).update(meta={"a": 1})
        self.sync("net", Network, self.network_data(name="Renamed"))
        self.assertDictEqual({"a": 1}, Network.objects.get(pk=1).meta)

    def test_netixlan_meta_is_stored(self):
        meta = {"flags": ["x"]}
        self.assertEqual((1, 0, 0), self.sync("netixlan", NetworkIXLan, self.netixlan_data(meta=meta)))
        self.assertDictEqual(meta, NetworkIXLan.objects.get(pk=1).meta)

    def test_netixlan_meta_is_updated(self):
        self.sync("netixlan", NetworkIXLan, self.netixlan_data(meta={"a": 1}))
        self.assertEqual((0, 1, 0), self.sync("netixlan", NetworkIXLan, self.netixlan_data(meta={"a": 2})))
        self.assertDictEqual({"a": 2}, NetworkIXLan.objects.get(pk=1).meta)

    def test_netixlan_meta_omitted(self):
        self.sync("netixlan", NetworkIXLan, self.netixlan_data())
        self.assertDictEqual({}, NetworkIXLan.objects.get(pk=1).meta)

        NetworkIXLan.objects.filter(pk=1).update(meta={"a": 1})
        self.sync("netixlan", NetworkIXLan, self.netixlan_data(speed=2000))
        netixlan = NetworkIXLan.objects.get(pk=1)
        self.assertEqual(2000, netixlan.speed)
        self.assertDictEqual({"a": 1}, netixlan.meta)

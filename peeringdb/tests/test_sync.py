from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from core.context_managers import SystemRequest, change_logging
from core.models import ObjectChange
from utils.testing import MockedResponse

from ..models import HiddenPeer, InternetExchange, IXLan, Network, NetworkIXLan, Organization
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

    def test_unknown_object_marked_deleted_is_skipped(self):
        data = [
            {"id": 1, "name": "Gone", "updated": "2021-01-01T00:00:00Z", "status": "deleted"},
            {"id": 2, "name": "New", "updated": "2021-01-01T00:00:00Z", "status": "ok"},
        ]
        response = MockedResponse(content={"data": data, "meta": {}})

        with patch("peeringdb.sync.requests.get", return_value=response):
            changes = PeeringDB().synchronise_objects("org", Organization)

        self.assertEqual((1, 0, 0), changes)
        self.assertEqual([2], list(Organization.objects.values_list("pk", flat=True)))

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

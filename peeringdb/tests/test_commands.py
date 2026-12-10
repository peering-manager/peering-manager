from io import StringIO
from unittest.mock import patch

from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command

from core.models import Job
from core.tests.jobs_utils import MockedQueueTestCase
from peering.models import AutonomousSystem

from ..jobs import PEERINGDB_SYNC_TIMEOUT, PeeringDBSynchronisationJob
from ..models import Synchronisation

MODULE = "peeringdb.management.commands.peeringdb_sync"


class PeeringDBSyncCommandTest(MockedQueueTestCase):
    @classmethod
    def setUpTestData(cls):
        cls.public = AutonomousSystem.objects.create(asn=15169, name="public")
        cls.private = AutonomousSystem.objects.create(asn=64512, name="private")

    def run_command(self, *args, **kwargs):
        out = StringIO()
        with (
            patch(f"{MODULE}.PeeringDB") as api,
            patch(f"{MODULE}.Command.setup_logging"),
            patch.object(AutonomousSystem, "synchronise_with_peeringdb", autospec=True) as sync_as,
        ):
            call_command("peeringdb_sync", *args, stdout=out, no_color=True, **kwargs)
        return api.return_value, sync_as, out.getvalue()

    def test_default_caches_data_and_updates_public_autonomous_systems(self):
        api, sync_as, output = self.run_command()
        api.update_local_database.assert_called_once_with()
        api.clear_local_database.assert_not_called()
        # The private AS is skipped
        sync_as.assert_called_once_with(self.public)
        self.assertIn("Caching data locally ... done", output)
        self.assertIn("AS15169 ... done", output)
        self.assertNotIn("AS64512", output)

    def test_flush_clears_and_does_nothing_else(self):
        api, sync_as, output = self.run_command("--flush")
        api.clear_local_database.assert_called_once_with()
        api.update_local_database.assert_not_called()
        sync_as.assert_not_called()
        self.assertIn("Removing cached data ... done", output)

    def test_tasks_queues_the_synchronisation_job_instead_of_syncing(self):
        with self.captureOnCommitCallbacks(execute=True):
            api, sync_as, output = self.run_command("--tasks")
        job = Job.objects.get()
        self.assertEqual(job.name, PeeringDBSynchronisationJob.name)
        self.assertEqual(job.object_type, ContentType.objects.get_for_model(Synchronisation, for_concrete_model=False))
        self.queue.enqueue.assert_called_once_with(
            PeeringDBSynchronisationJob.handle,
            job_id=str(job.job_id),
            job=job,
            job_timeout=PEERINGDB_SYNC_TIMEOUT,
        )
        api.update_local_database.assert_not_called()
        sync_as.assert_not_called()
        self.assertIn(f"task #{job.id}", output)

    def test_verbosity_zero_prints_nothing(self):
        api, sync_as, output = self.run_command(verbosity=0)
        api.update_local_database.assert_called_once_with()
        sync_as.assert_called_once_with(self.public)
        self.assertEqual("", output)

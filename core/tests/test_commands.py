from contextlib import redirect_stdout
from datetime import timedelta
from io import StringIO
from unittest.mock import MagicMock, Mock, call, patch

from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone
from requests.exceptions import ConnectionError as RequestsConnectionError

from core.enums import DataSourceStatus, JobStatus
from core.models import DataSource, Job, ObjectChange

URL = "https://example.invalid/releases"


def _age(model, pk, field, days):
    model.objects.filter(pk=pk).update(**{field: timezone.now() - timedelta(days=days)})


class HousekeepingCommandTest(TestCase):
    def setUp(self):
        cache.delete("latest_release")
        self.addCleanup(cache.delete, "latest_release")
        ct = ContentType.objects.get_for_model(DataSource)
        self.changes, self.jobs = {}, {}
        for days in (10, 89, 91):
            change = ObjectChange.objects.create(
                user_name="u",
                request_id="2d3a7a46-5a43-44a6-b8aa-3f9b0f1f6d6b",
                action="create",
                changed_object_type=ct,
                changed_object_id=1,
                object_repr="x",
            )
            _age(ObjectChange, change.pk, "time", days)
            self.changes[days] = change.pk
            job = Job.objects.create(
                name="j", job_id=f"00000000-0000-0000-0000-0000000000{days}", status=JobStatus.COMPLETED
            )
            _age(Job, job.pk, "created", days)
            self.jobs[days] = job.pk

    def run_command(self, response=None, side_effect=None):
        out = StringIO()
        with patch("core.system_jobs.requests.get", side_effect=side_effect) as get:
            get.return_value = response or MagicMock(json=list)
            call_command("housekeeping", stdout=out, no_color=True)
        return out.getvalue(), get

    def kept(self, model):
        return set(model.objects.values_list("pk", flat=True))

    @override_settings(CHANGELOG_RETENTION=90, JOB_RETENTION=90, RELEASE_CHECK_URL="")
    def test_expired_rows_deleted_and_recent_kept(self):
        output, get = self.run_command()
        self.assertEqual(self.kept(ObjectChange), {self.changes[10], self.changes[89]})
        self.assertEqual(self.kept(Job), {self.jobs[10], self.jobs[89]})
        self.assertIn("Finished.", output)
        get.assert_not_called()

    @override_settings(CHANGELOG_RETENTION=0, JOB_RETENTION=0, RELEASE_CHECK_URL="")
    def test_retention_disabled_keeps_everything(self):
        _, get = self.run_command()
        self.assertEqual(ObjectChange.objects.count(), 3)
        self.assertEqual(Job.objects.count(), 3)
        get.assert_not_called()

    @override_settings(CHANGELOG_RETENTION=30, JOB_RETENTION=5, RELEASE_CHECK_URL="")
    def test_each_retention_setting_applies_to_its_own_model(self):
        _, get = self.run_command()
        self.assertEqual(self.kept(ObjectChange), {self.changes[10]})
        self.assertFalse(Job.objects.exists())
        get.assert_not_called()

    @override_settings(CHANGELOG_RETENTION=0, JOB_RETENTION=0, RELEASE_CHECK_URL=URL)
    def test_release_check_caches_highest_stable_release(self):
        releases = [
            {"tag_name": "v1.2.0", "html_url": "u1"},
            {"tag_name": "v1.10.0", "html_url": "u10"},
            {"tag_name": "v2.0.0", "html_url": "u2", "prerelease": True},
            {"html_url": "no-tag"},
        ]
        _, get = self.run_command(response=MagicMock(json=lambda: releases))
        get.assert_called_once()
        self.assertEqual(get.call_args.kwargs["url"], URL)
        self.assertEqual(get.call_args.kwargs["timeout"], 15)
        version, url = cache.get("latest_release")
        self.assertEqual((str(version), url), ("1.10.0", "u10"))

    @override_settings(CHANGELOG_RETENTION=0, JOB_RETENTION=0, RELEASE_CHECK_URL=URL)
    def test_release_check_failure_does_not_abort(self):
        output, get = self.run_command(side_effect=RequestsConnectionError("down"))
        get.assert_called_once()
        self.assertIsNone(cache.get("latest_release"))
        self.assertIn("Finished.", output)

    def run_logged(self, **options):
        logged = StringIO()
        with redirect_stdout(logged), patch("core.system_jobs.requests.get"):
            call_command("housekeeping", stdout=StringIO(), no_color=True, **options)
        return logged.getvalue()

    @override_settings(CHANGELOG_RETENTION=0, JOB_RETENTION=0, RELEASE_CHECK_URL="")
    def test_job_progress_is_printed(self):
        self.assertIn("[INFO] CHANGELOG_RETENTION is 0; skipping changelog pruning\n", self.run_logged())

    @override_settings(CHANGELOG_RETENTION=0, JOB_RETENTION=0, RELEASE_CHECK_URL="")
    def test_verbosity_zero_hides_info_progress(self):
        self.assertNotIn("[INFO]", self.run_logged(verbosity=0))


class DataSourceCommandTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a = DataSource.objects.create(name="a", type="local", source_url="/nonexistent")
        cls.b = DataSource.objects.create(name="b", type="local", source_url="/nonexistent")

    def run_command(self, *args):
        out = StringIO()
        with patch.object(DataSource, "synchronise", autospec=True) as sync:
            call_command("datasource", *args, stdout=out, no_color=True)
        return sync, out.getvalue()

    def test_synchronise_by_name(self):
        sync, output = self.run_command("b")
        sync.assert_called_once()
        self.assertEqual(sync.call_args.args[0], self.b)
        # The mocked synchronisation leaves the status as "New"
        self.assertEqual(output, "[1] Synchronising b... New\n")

    def test_synchronise_all(self):
        sync, output = self.run_command("--all")
        self.assertEqual([c.args[0] for c in sync.call_args_list], [self.a, self.b])
        self.assertIn("[1] Synchronising a... New\n", output)
        self.assertIn("[2] Synchronising b... New\n", output)

    def test_several_names_print_finished(self):
        sync, output = self.run_command("a", "b")
        self.assertEqual(sync.call_count, 2)
        self.assertEqual(output, "[1] Synchronising a... New\n[2] Synchronising b... New\nFinished.\n")

    def test_unknown_name_is_an_error(self):
        with patch.object(DataSource, "synchronise") as sync, self.assertRaisesRegex(CommandError, "Invalid.*nope"):
            call_command("datasource", "a", "nope", no_color=True)
        sync.assert_not_called()

    def test_no_argument_is_an_error(self):
        with self.assertRaisesRegex(CommandError, "Must specify"):
            call_command("datasource", no_color=True)

    def test_failed_synchronisation_marks_source_failed(self):
        with patch.object(DataSource, "synchronise", side_effect=RuntimeError("boom")), self.assertRaises(RuntimeError):
            call_command("datasource", "a", stdout=StringIO(), no_color=True)
        self.a.refresh_from_db()
        self.assertEqual(self.a.status, DataSourceStatus.FAILED)


class RqWorkerCommandTest(TestCase):
    def run_command(self, *args):
        with (
            patch("core.management.commands.rqworker.reconcile_schedules") as reconcile,
            patch("django_rq.management.commands.rqworker.Command.handle") as parent,
        ):
            calls = Mock()
            calls.attach_mock(reconcile, "reconcile")
            calls.attach_mock(parent, "handle")
            call_command("rqworker", *args, no_color=True)
        return calls, parent

    def test_defaults_to_all_queues_with_scheduler(self):
        calls, parent = self.run_command()
        # Schedules are reconciled once, before the worker starts
        self.assertEqual([name for name, *_ in calls.mock_calls], ["reconcile", "handle"])
        self.assertEqual(calls.mock_calls[0], call.reconcile())
        self.assertEqual(parent.call_args.args, ("high", "default", "low"))
        self.assertTrue(parent.call_args.kwargs["with_scheduler"])

    def test_explicit_queue_is_kept(self):
        _, parent = self.run_command("low")
        self.assertEqual(parent.call_args.args, ("low",))
        self.assertTrue(parent.call_args.kwargs["with_scheduler"])

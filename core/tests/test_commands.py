from datetime import timedelta
from io import StringIO
from unittest.mock import MagicMock, patch

from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from requests.exceptions import ConnectionError as RequestsConnectionError

from core.enums import JobStatus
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

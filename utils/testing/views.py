from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ObjectDoesNotExist
from django.test.utils import override_settings
from django.urls import reverse

from core.enums import ObjectChangeAction
from core.models import ObjectChange
from peering_manager.models import ChangeLoggingMixin

from .base import ModelTestCase, TestCase
from .functions import disable_warnings, post_data

__all__ = ("ModelViewTestCase", "ViewTestCases")


class ModelViewTestCase(ModelTestCase):
    """
    Base `TestCase` for model views. Subclass to test individual views.
    """

    def _get_base_url(self):
        """
        Returns the base format for a URL for the test's model.
        """
        return f"{self.model._meta.app_label}:{self.model._meta.model_name}_{{}}"

    def _get_url(self, action, instance=None):
        """
        Returns the URL name for a specific action and optionally a specific instance.
        """
        url_format = self._get_base_url()

        # If no instance was provided, assume we don't need a unique identifier
        if instance is None:
            return reverse(url_format.format(action))
        return reverse(url_format.format(action), kwargs={"pk": instance.pk})


class ViewTestCases:
    class GetObjectViewTestCase(ModelViewTestCase):
        """
        Retrieves a single instance.
        """

        @override_settings(LOGIN_REQUIRED=False)
        def test_get_object_anonymous(self):
            # Make the request as an unauthenticated user
            self.client.logout()
            response = self.client.get(self._get_queryset().first().get_absolute_url())
            self.assertHttpStatus(response, 200)

        @override_settings(LOGIN_REQUIRED=True)
        def test_get_object_without_permission(self):
            instance = self._get_queryset().first()

            # Try GET without permission
            with disable_warnings("django.request"):
                self.assertHttpStatus(self.client.get(instance.get_absolute_url()), 403)

        @override_settings(LOGIN_REQUIRED=True)
        def test_get_object_with_permission(self):
            instance = self._get_queryset().first()

            self.add_permissions("view")

            # Try GET with permission
            self.assertHttpStatus(self.client.get(instance.get_absolute_url()), 200)

    class GetObjectConfigContextViewTestCase(ModelViewTestCase):
        """
        View the config context for an instance.
        """

        @override_settings(LOGIN_REQUIRED=True)
        def test_get_object_config_context_without_permission(self):
            instance = self._get_queryset().first()
            url = self._get_url("configcontext", instance)

            # Try GET without permission
            with disable_warnings("django.request"):
                self.assertHttpStatus(self.client.get(url), 403)

        @override_settings(LOGIN_REQUIRED=True)
        def test_get_object_config_context_with_permission(self):
            instance = self._get_queryset().first()
            url = self._get_url("configcontext", instance)

            self.add_permissions("view")

            # Try GET with permission
            self.assertHttpStatus(self.client.get(url), 200)

    class GetObjectChangelogViewTestCase(ModelViewTestCase):
        """
        View the changelog for an instance.
        """

        @override_settings(LOGIN_REQUIRED=True)
        def test_get_object_changelog(self):
            self.add_permissions("view")
            TestCase.add_permissions(self, "core.view_objectchange")
            url = self._get_url("changelog", self._get_queryset().first())
            self.assertHttpStatus(self.client.get(url), 200)

        @override_settings(LOGIN_REQUIRED=True)
        def test_get_object_changelog_htmx(self):
            self.add_permissions("view")
            TestCase.add_permissions(self, "core.view_objectchange")
            url = self._get_url("changelog", self._get_queryset().first())
            response = self.client.get(url, headers={"HX-Request": "true"})
            self.assertHttpStatus(response, 200)
            body = response.content.decode()
            self.assertIn('class="htmx-container"', body)
            # No bulk-action form on changelog tabs, so the OOB return-url
            # input must not fire, its target only exists on list views.
            self.assertNotIn('id="object-list-return-url"', body)
            self.assertNotIn("</html>", body.lower())
            self.assertNotIn("navbar-brand", body)

    class GetObjectJobsViewTestCase(ModelViewTestCase):
        """
        View the jobs for an instance (models that mix in `JobsMixin`).
        """

        @override_settings(LOGIN_REQUIRED=True)
        def test_get_object_jobs(self):
            url = self._get_url("jobs", self._get_queryset().first())
            self.assertHttpStatus(self.client.get(url), 200)

        @override_settings(LOGIN_REQUIRED=True)
        def test_get_object_jobs_htmx(self):
            url = self._get_url("jobs", self._get_queryset().first())
            response = self.client.get(url, headers={"HX-Request": "true"})
            self.assertHttpStatus(response, 200)
            body = response.content.decode()
            self.assertIn('class="htmx-container"', body)
            self.assertNotIn('id="object-list-return-url"', body)
            self.assertNotIn("</html>", body.lower())
            self.assertNotIn("navbar-brand", body)

    class GetObjectJournalViewTestCase(ModelViewTestCase):
        """
        View the journal for an instance (models that mix in `JournalingMixin`).
        """

        @override_settings(LOGIN_REQUIRED=True)
        def test_get_object_journal(self):
            self.add_permissions("view")
            TestCase.add_permissions(self, "extras.view_journalentry")
            url = self._get_url("journal", self._get_queryset().first())
            self.assertHttpStatus(self.client.get(url), 200)

        @override_settings(LOGIN_REQUIRED=True)
        def test_get_object_journal_htmx(self):
            self.add_permissions("view")
            TestCase.add_permissions(self, "extras.view_journalentry")
            url = self._get_url("journal", self._get_queryset().first())
            response = self.client.get(url, headers={"HX-Request": "true"})
            self.assertHttpStatus(response, 200)
            body = response.content.decode()
            self.assertIn('class="htmx-container"', body)
            self.assertNotIn('id="object-list-return-url"', body)
            self.assertNotIn("</html>", body.lower())
            self.assertNotIn("navbar-brand", body)

    class CreateObjectViewTestCase(ModelViewTestCase):
        """
        Create a single new instance.
        """

        form_data = {}

        def test_create_object_without_permission(self):
            # Try GET without permission
            with disable_warnings("django.request"):
                self.assertHttpStatus(self.client.get(self._get_url("add")), 403)

            # Try POST without permission
            request = {"path": self._get_url("add"), "data": post_data(self.form_data)}
            response = self.client.post(**request)
            with disable_warnings("django.request"):
                self.assertHttpStatus(response, 403)

        def test_create_object_with_permission(self):
            initial_count = self._get_queryset().count()

            self.add_permissions("add")

            # Try GET with permission
            self.assertHttpStatus(self.client.get(self._get_url("add")), 200)

            # Try POST with permission
            request = {"path": self._get_url("add"), "data": post_data(self.form_data)}
            self.assertHttpStatus(self.client.post(**request), 302)
            self.assertEqual(initial_count + 1, self._get_queryset().count())
            instance = self._get_queryset().order_by("pk").last()
            self.assertInstanceEqual(instance, self.form_data)

            # Verify ObjectChange creation
            if issubclass(instance.__class__, ChangeLoggingMixin):
                objectchanges = ObjectChange.objects.filter(
                    changed_object_type=ContentType.objects.get_for_model(instance),
                    changed_object_id=instance.pk,
                )
                self.assertEqual(len(objectchanges), 1)
                self.assertEqual(objectchanges[0].action, ObjectChangeAction.CREATE)

    class EditObjectViewTestCase(ModelViewTestCase):
        """
        Edit a single existing instance.
        """

        form_data = {}

        def test_edit_object_without_permission(self):
            instance = self._get_queryset().first()

            # Try GET without permission
            with disable_warnings("django.request"):
                self.assertHttpStatus(self.client.get(self._get_url("edit", instance)), 403)

            # Try POST without permission
            request = {
                "path": self._get_url("edit", instance),
                "data": post_data(self.form_data),
            }
            with disable_warnings("django.request"):
                self.assertHttpStatus(self.client.post(**request), 403)

        def test_edit_object_with_permission(self):
            instance = self._get_queryset().first()

            self.add_permissions("change")

            # Try GET with permission
            self.assertHttpStatus(self.client.get(self._get_url("edit", instance)), 200)

            # Try POST with permission
            request = {
                "path": self._get_url("edit", instance),
                "data": post_data(self.form_data),
            }
            self.assertHttpStatus(self.client.post(**request), 302)
            self.assertInstanceEqual(self._get_queryset().get(pk=instance.pk), self.form_data)

            # Verify ObjectChange creation
            if issubclass(instance.__class__, ChangeLoggingMixin):
                objectchanges = ObjectChange.objects.filter(
                    changed_object_type=ContentType.objects.get_for_model(instance),
                    changed_object_id=instance.pk,
                )
                self.assertEqual(len(objectchanges), 1)
                self.assertEqual(objectchanges[0].action, ObjectChangeAction.UPDATE)

    class DeleteObjectViewTestCase(ModelViewTestCase):
        """
        Delete a single instance.
        """

        def test_delete_object_without_permission(self):
            instance = self._get_queryset().first()

            # Try GET without permission
            with disable_warnings("django.request"):
                self.assertHttpStatus(self.client.get(self._get_url("delete", instance)), 403)

            # Try POST without permission
            request = {
                "path": self._get_url("delete", instance),
                "data": post_data({"confirm": True}),
            }
            with disable_warnings("django.request"):
                self.assertHttpStatus(self.client.post(**request), 403)

        def test_delete_object_with_permission(self):
            instance = self._get_queryset().first()

            self.add_permissions("delete")

            # Try GET with permission
            self.assertHttpStatus(self.client.get(self._get_url("delete", instance)), 200)

            # Try POST with permission
            request = {
                "path": self._get_url("delete", instance),
                "data": post_data({"confirm": True}),
            }
            self.assertHttpStatus(self.client.post(**request), 302)
            with self.assertRaises(ObjectDoesNotExist):
                self._get_queryset().get(pk=instance.pk)

            # Verify ObjectChange deletion
            if issubclass(instance.__class__, ChangeLoggingMixin):
                objectchanges = ObjectChange.objects.filter(
                    changed_object_type=ContentType.objects.get_for_model(instance),
                    changed_object_id=instance.pk,
                )
                self.assertEqual(len(objectchanges), 1)
                self.assertEqual(objectchanges[0].action, ObjectChangeAction.DELETE)

    class BulkEditObjectsViewTestCase(ModelViewTestCase):
        """
        Edit multiple instances, leaving the unselected ones untouched.
        """

        bulk_edit_data = {}

        def test_bulk_edit_objects(self):
            pk_list = list(self._get_queryset().order_by("pk").values_list("pk", flat=True))
            self.assertGreaterEqual(len(pk_list), 2, "Not enough objects to test bulk edit")
            selected, unselected = pk_list[:-1], pk_list[-1:]
            fields = list(self.bulk_edit_data)
            before = {o.pk: self.model_to_dict(o, fields) for o in self._get_queryset()}
            # An edit leaking to unselected objects is only visible if at least one of
            # their field values differs, form-only keys (e.g. `add_tags`) do not count
            for pk in unselected:
                shared = {k: v for k, v in self.bulk_edit_data.items() if k in before[pk]}
                self.assertNotEqual(
                    before[pk], shared, f"Unselected object already holds {type(self).__name__}.bulk_edit_data"
                )
            request = {
                "path": self._get_url("bulk_edit"),
                "data": {"pk": selected, "_apply": True, **post_data(self.bulk_edit_data)},
            }

            # Try POST without permission, nothing must change
            with disable_warnings("django.request"):
                self.assertHttpStatus(self.client.post(**request), 403)
            for instance in self._get_queryset():
                self.assertEqual(self.model_to_dict(instance, fields), before[instance.pk])

            # Try POST with permission
            self.add_permissions("change")
            self.assertHttpStatus(self.client.post(**request), 302)
            for instance in self._get_queryset().filter(pk__in=selected):
                self.assertInstanceEqual(instance, self.bulk_edit_data)
            for instance in self._get_queryset().filter(pk__in=unselected):
                self.assertEqual(self.model_to_dict(instance, fields), before[instance.pk])

            # Verify ObjectChange creation, only for selected instances
            if issubclass(self.model, ChangeLoggingMixin):
                objectchanges = ObjectChange.objects.filter(
                    changed_object_type=ContentType.objects.get_for_model(self.model)
                )
                for pk in selected:
                    self.assertEqual(
                        [c.action for c in objectchanges.filter(changed_object_id=pk)],
                        [ObjectChangeAction.UPDATE],
                    )
                self.assertFalse(objectchanges.filter(changed_object_id__in=unselected).exists())

    class BulkDeleteObjectsViewTestCase(ModelViewTestCase):
        """
        Delete multiple instances, leaving the unselected ones in place.
        """

        def test_bulk_delete_objects(self):
            pk_list = list(self._get_queryset().order_by("pk").values_list("pk", flat=True))
            self.assertGreaterEqual(len(pk_list), 2, "Not enough objects to test bulk delete")
            selected, unselected = pk_list[:-1], pk_list[-1:]
            request = {
                "path": self._get_url("bulk_delete"),
                "data": {"pk": selected, "confirm": True, "_confirm": True},
            }

            # Try POST without permission, nothing must be deleted
            with disable_warnings("django.request"):
                self.assertHttpStatus(self.client.post(**request), 403)
            self.assertEqual(self._get_queryset().count(), len(pk_list))

            self.add_permissions("delete")

            # Without `_confirm` the view only renders the confirmation page
            response = self.client.post(self._get_url("bulk_delete"), {"pk": selected})
            self.assertHttpStatus(response, 200)
            self.assertEqual(self._get_queryset().count(), len(pk_list))

            # Confirm the deletion
            self.assertHttpStatus(self.client.post(**request), 302)
            self.assertFalse(self._get_queryset().filter(pk__in=selected).exists())
            self.assertEqual(self._get_queryset().filter(pk__in=unselected).count(), len(unselected))

            # Verify ObjectChange deletion, only for selected instances
            if issubclass(self.model, ChangeLoggingMixin):
                objectchanges = ObjectChange.objects.filter(
                    changed_object_type=ContentType.objects.get_for_model(self.model)
                )
                for pk in selected:
                    self.assertEqual(
                        [c.action for c in objectchanges.filter(changed_object_id=pk)],
                        [ObjectChangeAction.DELETE],
                    )
                self.assertFalse(objectchanges.filter(changed_object_id__in=unselected).exists())

    class ListObjectsViewTestCase(ModelViewTestCase):
        """
        Retrieve multiple instances.
        """

        @override_settings(LOGIN_REQUIRED=False)
        def test_list_objects_anonymous(self):
            # Make the request as an unauthenticated user
            self.client.logout()
            response = self.client.get(self._get_url("list"))
            self.assertHttpStatus(response, 200)

        @override_settings(LOGIN_REQUIRED=True)
        def test_list_objects_without_permission(self):
            # Try GET without permission
            with disable_warnings("django.request"):
                self.assertHttpStatus(self.client.get(self._get_url("list")), 403)

        @override_settings(LOGIN_REQUIRED=True)
        def test_list_objects_with_permission(self):
            self.add_permissions("view")

            # Try GET with permission, without bulk actions the table must still be in the container that the quick search
            # form targets
            response = self.client.get(self._get_url("list"))
            self.assertHttpStatus(response, 200)
            self.assertIn('class="htmx-container"', response.content.decode())

        @override_settings(LOGIN_REQUIRED=True)
        def test_list_objects_htmx(self):
            # delete perm enables the bulk_delete action, which is what gates
            # the OOB return-url swap asserted below
            self.add_permissions("view", "delete")
            response = self.client.get(self._get_url("list"), headers={"HX-Request": "true"})
            self.assertHttpStatus(response, 200)
            body = response.content.decode()
            self.assertIn('class="htmx-container"', body)
            self.assertIn('id="object-list-return-url"', body)
            self.assertNotIn("</html>", body.lower())
            self.assertNotIn("sidebar-menu", body)
            self.assertNotIn("navbar-brand", body)

    class PrimaryObjectViewTestCase(
        GetObjectViewTestCase,
        GetObjectChangelogViewTestCase,
        CreateObjectViewTestCase,
        EditObjectViewTestCase,
        DeleteObjectViewTestCase,
        ListObjectsViewTestCase,
        BulkEditObjectsViewTestCase,
        BulkDeleteObjectsViewTestCase,
    ):
        """
        `TestCase` suitable for testing all standard `View` functions for primary
        objects.
        """

        maxDiff = None

    class OrganizationalObjectViewTestCase(
        GetObjectViewTestCase,
        CreateObjectViewTestCase,
        EditObjectViewTestCase,
        DeleteObjectViewTestCase,
        ListObjectsViewTestCase,
        BulkEditObjectsViewTestCase,
        BulkDeleteObjectsViewTestCase,
    ):
        """
        `TestCase` suitable for all organizational objects such as tags.
        """

        maxDiff = None

    class ContextualObjectViewTestCase(
        GetObjectViewTestCase,
        GetObjectChangelogViewTestCase,
        CreateObjectViewTestCase,
        EditObjectViewTestCase,
        DeleteObjectViewTestCase,
        BulkEditObjectsViewTestCase,
        BulkDeleteObjectsViewTestCase,
    ):
        """
        `TestCase` suitable for all contextual objects (no global list).
        """

        maxDiff = None

    class ReadOnlyObjectViewTestCase(GetObjectViewTestCase, ListObjectsViewTestCase):
        """
        `TestCase` suitable for all objects that are not created by a user.
        """

        maxDiff = None

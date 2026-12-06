from django.contrib.auth.models import User

from peering.models import AutonomousSystem

from ..testing import ModelTestCase


class ModelTestCaseTest(ModelTestCase):
    model = AutonomousSystem

    def test_remove_permissions(self):
        self.add_permissions("view")
        user = User.objects.get(pk=self.user.pk)
        self.assertTrue(user.has_perm("peering.view_autonomoussystem"))

        self.remove_permissions("view")
        # Re-fetch the user to bypass Django's permission cache
        user = User.objects.get(pk=self.user.pk)
        self.assertFalse(user.has_perm("peering.view_autonomoussystem"))

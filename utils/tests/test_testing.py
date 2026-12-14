import logging

from django.contrib.auth.models import User
from django.test import SimpleTestCase

from peering.models import AutonomousSystem

from ..testing import ModelTestCase
from ..testing.functions import disable_warnings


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


class DisableWarningsTest(SimpleTestCase):
    def test_level_restored_on_exception(self):
        logger = logging.getLogger("peering_manager.test_disable_warnings")
        self.addCleanup(logger.setLevel, logger.level)
        logger.setLevel(logging.WARNING)

        with self.assertRaises(ValueError), disable_warnings(logger.name):
            self.assertEqual(logging.ERROR, logger.level)
            raise ValueError

        self.assertEqual(logging.WARNING, logger.level)

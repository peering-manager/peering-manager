import importlib.util
import os
import sys
import types
from unittest.mock import patch

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

CC_CONTACTS_MESSAGE = "EMAIL['CC_CONTACTS'] must be a list of (address, name) tuples."


class EmailCCContactsSettingTest(SimpleTestCase):
    """
    The settings module is evaluated at import time, so each test executes a
    private copy of it against a throw-away configuration module built from
    fresh literals. The fake module is only in `sys.modules` and the
    environment while the copy runs, nothing is left in either afterwards,
    and `django.conf.settings` is never touched.
    """

    def load_settings(self, **configuration):
        fake = types.ModuleType("fake_peering_manager_configuration")
        fake.__dict__.update(
            # The smallest set that lets the settings module run to the end
            ALLOWED_HOSTS=[],
            SECRET_KEY="x",
            DATABASE={},
            REDIS={"tasks": {}, "caching": {}},
            CENSUS_REPORTING_ENABLED=False,
            **configuration,
        )

        origin = importlib.util.find_spec("peering_manager.settings").origin
        spec = importlib.util.spec_from_file_location("settings_under_test", origin)
        module = importlib.util.module_from_spec(spec)
        with (
            patch.dict(sys.modules, {fake.__name__: fake}),
            patch.dict(os.environ, {"PEERINGMANAGER_CONFIGURATION": fake.__name__}),
        ):
            spec.loader.exec_module(module)
        return module

    def test_valid_contacts(self):
        contacts = [("noc@example.com", "NOC"), ("netops@example.com", "NetOps Team")]
        module = self.load_settings(EMAIL={"CC_CONTACTS": contacts})
        self.assertListEqual(contacts, module.EMAIL_CC_CONTACTS)

    def test_empty_or_absent_contacts(self):
        self.assertListEqual([], self.load_settings(EMAIL={"CC_CONTACTS": []}).EMAIL_CC_CONTACTS)
        self.assertListEqual([], self.load_settings(EMAIL={"FROM_ADDRESS": "pm@example.com"}).EMAIL_CC_CONTACTS)
        self.assertListEqual([], self.load_settings().EMAIL_CC_CONTACTS)

    def test_malformed_contacts(self):
        for contacts in [
            ["noc@example.com"],  # Bare address
            [("noc@example.com", "NOC"), "netops@example.com"],  # One bad entry among good ones
            [("noc@example.com",)],  # Tuple too short
            [("noc@example.com", "NOC", "extra")],  # Tuple too long
            [["noc@example.com", "NOC"]],  # List instead of tuple
            "noc@example.com",  # Bare string
        ]:
            with self.subTest(contacts=contacts), self.assertRaisesMessage(ImproperlyConfigured, CC_CONTACTS_MESSAGE):
                self.load_settings(EMAIL={"CC_CONTACTS": contacts})

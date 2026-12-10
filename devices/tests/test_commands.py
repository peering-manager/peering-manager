from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase

from core.models import DataSource, Job

from ..jobs import poll_bgp_sessions, push_configuration_to_data_source, set_napalm_configuration
from ..models import Configuration, Platform, Router


def run(name, *args, **kwargs):
    out, err = StringIO(), StringIO()
    # `self.style` colours by the process's real stdout, not by the stream given here
    call_command(name, *args, stdout=out, stderr=err, no_color=True, **kwargs)
    return out.getvalue(), err.getvalue()


def router(host, **kwargs):
    return Router.objects.create(name=host, hostname=host, **kwargs)


class CommandTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        # Nothing here needs a NAPALM driver, so the platform has none
        cls.platform = Platform.objects.create(name="Test OS", slug="test-os")
        cls.template = Configuration.objects.create(name="Tpl", template="host {{ router.hostname }}")

    def assert_enqueued(self, name, func, expected, callbacks, out):
        """
        Compare what `--tasks` created: the `Job` rows, the (unexecuted) on-commit
        callbacks, which hold what would be sent to Redis, and the printed output.
        `expected` is a list of `(hostname, extra positional arguments)`.
        """
        jobs = list(Job.objects.filter(name=name).order_by("pk"))
        self.assertEqual([j.object.hostname for j in jobs], [host for host, _ in expected])
        self.assertEqual(len(callbacks), len(expected))
        for callback, job, (host, extra) in zip(callbacks, jobs, expected, strict=True):
            self.assertEqual(callback.func, func.delay)
            self.assertEqual(callback.args[0].hostname, host)
            self.assertEqual(callback.args[1:], extra)
            self.assertEqual(callback.keywords, {"job_id": str(job.job_id), "job": job})
        lines = "".join(f"  - {job.object.hostname} ... task #{job.pk}\n" for job in jobs)
        self.assertTrue(out.endswith(lines))


class ConfigureRoutersTest(CommandTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        router("a", configuration_template=cls.template, platform=cls.platform)
        router("b", configuration_template=cls.template, platform=cls.platform)
        router("no-template", platform=cls.platform)
        router("no-platform", configuration_template=cls.template)

    def run_cmd(self, *args, result=(None, "diff"), effects=None, **kwargs):
        with (
            patch.object(Router, "render_configuration", autospec=True, return_value="cfg") as render,
            patch.object(
                Router, "set_napalm_configuration", autospec=True, return_value=result, side_effect=effects
            ) as setter,
        ):
            out, _ = run("configure_routers", *args, **kwargs)
        return out, render, setter

    def calls(self, setter):
        return [(c.args[0].hostname, c.args[1], c.kwargs) for c in setter.call_args_list]

    def test_selection_and_commit_check_default(self):
        out, render, setter = self.run_cmd()
        # Only routers with a template and a platform; check first (commit=False), then commit
        self.assertEqual(
            self.calls(setter),
            [
                ("a", "cfg", {"commit": False}),
                ("a", "cfg", {"commit": True}),
                ("b", "cfg", {"commit": False}),
                ("b", "cfg", {"commit": True}),
            ],
        )
        self.assertEqual(render.call_count, 2)
        self.assertEqual(out, "[*] Deploying configurations\n  - a ... success\n  - b ... success\n")

    def test_no_changes_does_not_commit(self):
        _, _, setter = self.run_cmd(result=(None, ""))
        self.assertEqual(self.calls(setter), [("a", "cfg", {"commit": False}), ("b", "cfg", {"commit": False})])

    def test_no_commit_check(self):
        _, _, setter = self.run_cmd("--no-commit-check")
        self.assertEqual(self.calls(setter), [("a", "cfg", {"commit": True}), ("b", "cfg", {"commit": True})])

    def test_check_error_is_reported_and_run_continues(self):
        out, _, setter = self.run_cmd(result=("boom", None))
        self.assertEqual(self.calls(setter), [("a", "cfg", {"commit": False}), ("b", "cfg", {"commit": False})])
        self.assertEqual(out, "[*] Deploying configurations\n  - a ... failed\n  - b ... failed\n")

    def test_commit_error_is_reported_and_run_continues(self):
        effects = [(None, "diff"), ("boom", None), (None, "diff"), (None, "diff")]
        out, _, setter = self.run_cmd(effects=effects)
        self.assertEqual(setter.call_count, 4)
        self.assertEqual(out, "[*] Deploying configurations\n  - a ... failed\n  - b ... success\n")

    def test_limit(self):
        out, _, setter = self.run_cmd("--limit", "b,no-template", "--no-commit-check")
        self.assertEqual(self.calls(setter), [("b", "cfg", {"commit": True})])
        self.assertEqual(out, "[*] Deploying configurations\n  - b ... success\n")

    def test_config_override(self):
        other = Configuration.objects.create(name="Other", template="x")
        seen = []
        with (
            patch.object(
                Router,
                "render_configuration",
                autospec=True,
                side_effect=lambda r: seen.append(r.configuration_template) or "cfg",
            ),
            patch.object(Router, "set_napalm_configuration", autospec=True, return_value=(None, "")),
        ):
            out, _ = run("configure_routers", "-c", "Other")
            self.assertEqual(seen, [other, other])
            self.assertEqual(
                out,
                "[*] Selecting configuration template 'Other'\n[*] Deploying configurations\n"
                "  - a ... success\n  - b ... success\n",
            )
        # Not saved
        self.assertEqual(
            set(Router.objects.filter(name__in=["a", "b"]).values_list("configuration_template", flat=True)),
            {self.template.pk},
        )

    def test_tasks(self):
        with self.captureOnCommitCallbacks() as callbacks:
            out, render, setter = self.run_cmd("--tasks")
        self.assert_enqueued(
            "commands.configure_routers", set_napalm_configuration, [("a", (True,)), ("b", (True,))], callbacks, out
        )
        self.assertEqual((render.call_count, setter.call_count), (0, 0))

    def test_tasks_ignores_no_commit_check(self):
        # In task mode the job is always enqueued with `commit` true, whatever
        # `--no-commit-check` says (its help text says it has no effect there)
        with self.captureOnCommitCallbacks() as callbacks:
            out, _, setter = self.run_cmd("--tasks", "--no-commit-check")
        self.assert_enqueued(
            "commands.configure_routers", set_napalm_configuration, [("a", (True,)), ("b", (True,))], callbacks, out
        )
        self.assertEqual(setter.call_count, 0)

    def test_quiet(self):
        out, _, setter = self.run_cmd(verbosity=0)
        self.assertEqual((out, setter.call_count), ("", 4))

    def test_no_router(self):
        out, _, setter = self.run_cmd("--limit", "none")
        self.assertEqual((out, setter.call_count), ("[*] Deploying configurations\n", 0))


class PollBGPSessionsTest(CommandTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        router("a", poll_bgp_sessions_state=True)
        router("b", poll_bgp_sessions_state=True, platform=cls.platform)
        router("off", platform=cls.platform)

    def run_cmd(self, *args, result=(True, 3), **kwargs):
        with patch.object(Router, "poll_bgp_sessions", autospec=True, return_value=result) as poll:
            out, _ = run("poll_bgp_sessions", *args, **kwargs)
        return out, poll

    def test_selects_routers_with_polling_enabled(self):
        out, poll = self.run_cmd()
        self.assertEqual([c.args[0].hostname for c in poll.call_args_list], ["a", "b"])
        self.assertEqual(out, "[*] Polling BGP sessions state\n  - a ... success\n  - b ... success\n")

    def test_limit(self):
        out, poll = self.run_cmd("-l", "b,off")
        self.assertEqual([c.args[0].hostname for c in poll.call_args_list], ["b"])
        self.assertEqual(out, "[*] Polling BGP sessions state\n  - b ... success\n")

    def test_tasks(self):
        with self.captureOnCommitCallbacks() as callbacks:
            out, poll = self.run_cmd("--tasks")
        self.assert_enqueued("commands.poll_bgp_sessions", poll_bgp_sessions, [("a", ()), ("b", ())], callbacks, out)
        poll.assert_not_called()

    def test_quiet_and_no_router(self):
        out, poll = self.run_cmd(verbosity=0)
        self.assertEqual((out, poll.call_count), ("", 2))
        out, poll = self.run_cmd("--limit", "none")
        self.assertEqual((out, poll.call_count), ("[*] Polling BGP sessions state\n", 0))


class PushToDataSourcesTest(CommandTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        source = DataSource.objects.create(name="DS", type="local", source_url="file:///var/tmp/ds/")
        router("a", configuration_template=cls.template, data_source=source)
        router("b", configuration_template=cls.template, data_source=source)
        router("no-source", configuration_template=cls.template)
        router("no-template", data_source=source)

    def run_cmd(self, *args, **kwargs):
        with patch.object(Router, "push", autospec=True) as push:
            out, _ = run("push_to_data_sources", *args, **kwargs)
        return out, push

    def test_selection_and_push_arguments(self):
        out, push = self.run_cmd()
        self.assertEqual(
            [(c.args[0].hostname, c.args[1:], c.kwargs) for c in push.call_args_list],
            [("a", (), {"save": True}), ("b", (), {"save": True})],
        )
        self.assertEqual(out, "[*] Pushing configurations\n  - a ... success\n  - b ... success\n")

    def test_limit(self):
        out, push = self.run_cmd("--limit", "b,no-source")
        self.assertEqual([c.args[0].hostname for c in push.call_args_list], ["b"])
        self.assertEqual(out, "[*] Pushing configurations\n  - b ... success\n")

    def test_exception_is_swallowed_and_run_continues(self):
        with patch.object(Router, "push", autospec=True, side_effect=[RuntimeError("x"), None]) as push:
            out, _ = run("push_to_data_sources")
        self.assertEqual([c.args[0].hostname for c in push.call_args_list], ["a", "b"])
        self.assertEqual(out, "[*] Pushing configurations\n  - a ... failed\n  - b ... success\n")

    def test_tasks(self):
        with self.captureOnCommitCallbacks() as callbacks:
            out, push = self.run_cmd("--tasks")
        self.assert_enqueued(
            "commands.push_to_data_sources", push_configuration_to_data_source, [("a", ()), ("b", ())], callbacks, out
        )
        push.assert_not_called()

    def test_quiet_and_no_router(self):
        out, push = self.run_cmd(verbosity=0)
        self.assertEqual((out, push.call_count), ("", 2))
        out, push = self.run_cmd("--limit", "none")
        self.assertEqual((out, push.call_count), ("[*] Pushing configurations\n", 0))

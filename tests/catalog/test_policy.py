"""Exercise the admin command without contacting GitHub or reading a credential."""

import copy
import io
import re
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from scripts.github import configure as admin


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.settings = {"default_branch": "production"}
        self.rulesets = []
        self.writes = []
        workflow = (admin.ROOT / ".github/workflows/catalog-check.yml").read_text()
        jobs = re.search(r"check: \[([a-z, ]+)\]", workflow).group(1).split(", ")
        self.runs = [
            {"name": "catalog-" + job, "app": {"id": 15368}, "head_sha": "abc", "conclusion": "success"}
            for job in jobs
        ]
        self.enterContext(patch.object(admin, "api", self.api))
        self.enterContext(redirect_stdout(io.StringIO()))

    def api(self, path="", method="GET", data=None):
        endpoint = path.split("?")[0]
        if method != "GET":
            self.writes.append((method, path))
        if not endpoint:
            self.settings.update(data or {})
            return self.settings
        if endpoint == "/branches/production":
            return {"commit": {"sha": "abc"}}
        if endpoint == "/codeowners/errors":
            return {"errors": []}
        if endpoint == "/commits/abc/check-runs":
            return {"check_runs": self.runs}
        if endpoint == "/rulesets":
            if method == "POST":
                self.rulesets.append({"id": 7, **copy.deepcopy(data)})
                return self.rulesets[0]
            return self.rulesets
        if endpoint == "/rulesets/7":
            return self.rulesets[0]
        if endpoint == "/rules/branches/production":
            return [{"ruleset_id": 7, **r} for r in self.rulesets[0]["rules"]]
        raise AssertionError(path)

    def test_apply_once_then_verify_without_writes(self):
        with self.assertRaisesRegex(RuntimeError, "absent"):
            admin.configure()
        self.assertFalse(self.writes)
        admin.configure(apply=True)
        self.assertEqual(self.writes, [("POST", "/rulesets"), ("PATCH", ""), ("PATCH", "")])
        self.writes.clear()
        admin.configure(apply=True)
        admin.configure()
        self.assertFalse(self.writes)
        self.assertEqual(len(self.runs), 5)

    def test_failed_or_untrusted_check_prevents_installation(self):
        for change in ({"conclusion": "failure"}, {"app": {"id": 42}}, {"head_sha": "old"}):
            with self.subTest(change=change), patch.dict(self.runs[0], change):
                with self.assertRaisesRegex(RuntimeError, "successful and unique"):
                    admin.configure(apply=True)
                self.assertFalse(self.writes)

    def test_preserve_divergent_rules(self):
        admin.configure(apply=True)
        self.rulesets[0]["rules"].append({"type": "required_signatures"})
        self.writes.clear()
        with self.assertRaisesRegex(RuntimeError, "differs"):
            admin.configure(apply=True)
        self.assertFalse(self.writes)

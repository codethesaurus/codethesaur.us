"""Tests for workflows that provide required pull-request checks."""
import re
from pathlib import Path

from django.test import SimpleTestCase


PROJECT_ROOT = Path(__file__).resolve().parents[2]
REQUIRED_CHECK_WORKFLOWS = (
    '.github/workflows/run-unit-tests.yml',
    '.github/workflows/validate-meta-info-file.yml',
    '.github/workflows/validate-language-info-files.yml',
    '.github/workflows/security.yml',
)


class TestRequiredCheckWorkflows(SimpleTestCase):
    def test_required_checks_run_for_every_pull_request(self):
        for workflow_path in REQUIRED_CHECK_WORKFLOWS:
            with self.subTest(workflow=workflow_path):
                workflow = (PROJECT_ROOT / workflow_path).read_text()
                trigger = re.search(
                    r'^  pull_request:\n(.*?)(?=^  [A-Za-z_]+:|^jobs:)',
                    workflow,
                    re.MULTILINE | re.DOTALL,
                )

                self.assertIsNotNone(trigger, 'pull_request trigger is missing')
                self.assertNotRegex(trigger.group(1), r'^    (branches|paths):')
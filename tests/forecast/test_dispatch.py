"""Railway requests a protected release, with no direct publication rights."""
import json
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from deploy.railway.catalog import dispatch


class DispatchTests(TestCase):
    def setUp(self):
        self.store = Mock()
        self.store.read.return_value = b'{}'
        self.api = Mock()
        self.responses = [[], {'workflow_runs': []}, {'workflow_run_id': 42}]
        self.api.side_effect = self.responses
        self.changes = self.enterContext(patch.object(dispatch, 'advances', return_value=['forecast.wind.gfs']))
        self.enterContext(patch.object(dispatch, 'fetch', return_value=b'{}'))

    def tick(self, dry_run=False):
        return dispatch.tick(self.store, api=self.api, dry_run=dry_run)

    def test_one_request_for_production_rolling_only(self):
        self.assertEqual(self.tick(), {'status': 'requested', 'advances': 1, 'workflow_run_id': 42})
        self.store.read.assert_called_once_with('operational-health.json')
        self.api.assert_called_with('/actions/workflows/catalog-pages.yml/dispatches',
                                    {'ref': 'production', 'inputs': {'rolling': True}})

    def test_idle(self):
        self.changes.return_value = []
        self.assertEqual(self.tick()['status'], 'unchanged')
        self.api.assert_not_called()

    def test_hold(self):
        self.responses[0].append({'ref': dispatch.HOLD})
        self.assertEqual(self.tick()['status'], 'hold')
        self.assertEqual(self.api.call_count, 1)

    def test_busy(self):
        self.responses[1]['workflow_runs'].append({'status': 'waiting'})
        self.assertEqual(self.tick()['status'], 'busy')
        self.assertEqual(self.api.call_count, 2)

    def test_no_retry_on_uncertain_result(self):
        self.responses[2] = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.tick()
        self.assertEqual(self.api.call_count, 3)

    def test_dry_run_never_dispatches(self):
        self.assertEqual(self.tick(True)['status'], 'dry-run')
        self.assertEqual(self.api.call_count, 2)

    def test_dispatch_error_is_sanitized(self):
        with patch.object(dispatch, 'Candidates'), patch.object(dispatch, 'tick') as tick, \
                patch.object(dispatch.sys, 'argv', ['dispatch']), patch('builtins.print') as log:
            tick.side_effect = HTTPError('private-url', 403, 'private-response', {}, None)
            self.assertEqual(dispatch.main(), 1)
            tick.side_effect.close()
            line = log.call_args.args[0]
            self.assertNotIn('private', line)
            self.assertEqual(json.loads(line)['http_status'], 403)

from datetime import datetime, timezone
import json
import unittest
from unittest.mock import Mock, patch

from deploy.railway.catalog import watch
from scripts import forecast_alert as alert

NOW = datetime(2026, 12, 23, 19, 48, tzinfo=timezone.utc)


class WatchTests(unittest.TestCase):
    def test_only_successful_verification_counts(self):
        api = Mock()
        run = dict(id=11, run_attempt=2, head_branch='production', event='workflow_dispatch', conclusion='success')
        job = dict(name='publish', conclusion='success', completed_at='2026-12-23T19:00:00Z',
                   steps=[dict(name='Verify live production publication', conclusion='success')])
        api.side_effect = [dict(workflow_runs=[dict(run, event='push'), dict(run, id=12), run]),
                           dict(jobs=[dict(job, conclusion='skipped')]), dict(jobs=[job])]
        self.assertEqual(watch.promotion(api), job['completed_at'])
        api.assert_called_with('/actions/runs/11/attempts/2/jobs')
        api.side_effect = [dict(workflow_runs=[run]), dict(jobs=[dict(job, steps=[])])]
        self.assertIsNone(watch.promotion(api))

    def test_bad_private_inputs_do_not_suppress_signed_out_check(self):
        probe = dict(status='critical', publication_alerts=[], datasets={}, hold=False)
        with patch.object(watch, 'run', return_value=probe) as run:
            store = Mock()
            store.read.side_effect = ValueError('private')
            result = watch.inspect(store, Mock(side_effect=TimeoutError()), NOW)
            self.assertEqual(watch.state(result), 'critical')
            self.assertEqual(run.call_args.args[0], {'datasets': {}})
            self.assertNotIn('private', json.dumps(result))

    def test_expiry_budget_and_hold(self):
        row = dict(public=dict(expires_at='2026-12-23T20:00:00Z', verified_views=5), alerts=[])
        probe = dict(status='ok', publication_alerts=[], datasets={'a': row}, hold=False)
        with patch.object(watch, 'run', return_value=probe), patch.object(watch, 'producer', return_value={}):
            store = Mock()
            store.read.return_value = b'{}'
            result = watch.inspect(store, Mock(side_effect=TimeoutError()), NOW)
            self.assertEqual((watch.state(result), result['seconds_left']), ('expiring', 720))
            self.assertEqual(watch.state(dict(result, hold=True)), 'held')
            self.assertEqual(watch.state(dict(result, status='critical')), 'critical')

    def test_drill_cannot_clear_incident_and_repeated_alerts_are_quiet(self):
        history = []
        def api(path, *args):
            if args and args[0] == '-f':
                self.assertEqual(path, alert.THREAD)
                history.insert(0, dict(body=args[1][5:], user=dict(login='github-actions[bot]')))
            return [list(reversed(history))]
        with patch.object(alert, 'api', side_effect=api):
            for stage in ['healthy', 'critical', 'critical', 'drill', 'drill-clear', 'critical', 'healthy']:
                alert.relay(stage, NOW)
            self.assertEqual(len(history), 4)
            self.assertIn('Recovered', history[0]['body'])
            with self.assertRaises(ValueError):
                alert.relay('unknown', NOW)

    def test_watchdog_ignores_drills_and_old_heartbeats(self):
        event = dict(display_title='Forecast delivery healthy', created_at='2026-12-23T19:40:00Z')
        with patch.object(alert, 'api') as api:
            old = dict(event, created_at='2026-12-23T19:17:00Z')
            drill = dict(event, display_title='Forecast delivery drill')
            for events, expected in [([event], False), ([drill], False), ([drill, old], True), ([old], True)]:
                api.return_value = dict(workflow_runs=events)
                self.assertEqual(alert.missing(NOW), expected)

    def test_probe_only_never_dispatches(self):
        with patch.object(watch.sys, 'argv', ['watch', '--probe']), patch.object(watch, 'Candidates'), \
                patch.object(watch, 'inspect', side_effect=TimeoutError('private')), \
                patch.object(watch.dispatch, 'main') as tick, patch.object(watch, 'notify') as send:
            self.assertEqual(watch.main(), 1)
            tick.assert_not_called()
            send.assert_not_called()

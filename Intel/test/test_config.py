"""Settings: frozen defaults, validated Mongo overrides that fail loudly."""
import unittest

from pydantic import ValidationError

from intel.config import DEFAULTS, load_settings, save_overrides
from intel.store import SETTINGS_COLLECTION

from _intel_testdb import IntelDbTestCase


class ConfigTest(IntelDbTestCase):
    def test_defaults_without_document(self):
        self.assertEqual(load_settings(self.db), DEFAULTS)
        self.assertEqual(DEFAULTS.llm.models.annotate, 'claude-haiku-5-5')
        self.assertEqual(DEFAULTS.llm.models.brief, 'claude-opus-5-5')
        self.assertEqual(DEFAULTS.llm.model_for('annotate'), 'claude-haiku-5-5')
        self.assertEqual(DEFAULTS.llm.cap_for('annotate'), 1.0)

    def test_nested_override_applies(self):
        save_overrides(self.db, {'theme': {'min_events': 6}})
        settings = load_settings(self.db)
        self.assertEqual(settings.theme.min_events, 6)
        self.assertEqual(settings.theme.min_authors, DEFAULTS.theme.min_authors)

    def test_unknown_key_fails_loudly(self):
        with self.assertRaises(ValueError) as ctx:
            save_overrides(self.db, {'theme': {'min_event': 6}})
        self.assertIn('min_event', str(ctx.exception))
        self.assertEqual(self.db[SETTINGS_COLLECTION].count_documents({}), 0)

    def test_stored_bad_override_fails_on_load(self):
        self.db[SETTINGS_COLLECTION].insert_one({'_id': 'global', 'overrides': {'bogus': 1}})
        with self.assertRaises(ValueError) as ctx:
            load_settings(self.db)
        self.assertIn('bogus', str(ctx.exception))

    def test_wrong_type_fails(self):
        with self.assertRaises(ValueError):
            save_overrides(self.db, {'cadence': {'news_minutes': 'five'}})

    def test_purpose_without_cap_rejected(self):
        with self.assertRaises(ValueError):
            save_overrides(self.db, {'llm': {'models': {'new_purpose': 'claude-opus-5-5'}}})

    def test_typo_inside_dict_like_sections_rejected(self):
        for overrides in ({'llm': {'daily_usd_caps': {'anotate': 0.5}}},
                          {'health': {'stale_minutes': {'yt': 60}}},
                          {'llm': {'prices_per_mtok': {'claude-haiku-5.5': [1, 2]}}}):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                save_overrides(self.db, overrides)

    def test_evening_times_out_of_order_are_rejected(self):
        for overrides in ({'after_close': {'last_run_time': '17:00'}}, {'after_close': {'last_run_time': '21:30'}},
                          {'after_close': {'final_time': '17:00'}}, {'after_close': {'final_time': '22:30'}},
                          {'cadence': {'after_close_time': '22:00'}}):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError) as ctx:
                save_overrides(self.db, overrides)
            self.assertIn('last_run_time', str(ctx.exception))
        self.assertEqual(self.db[SETTINGS_COLLECTION].count_documents({}), 0)
        save_overrides(self.db, {'cadence': {'after_close_time': '18:00'},
                                 'after_close': {'final_time': '18:00', 'last_run_time': '18:00'}})
        self.assertEqual(load_settings(self.db).evening_runs(), ['18:00'])

    def test_mail_retries_that_would_cross_midnight_are_rejected(self):
        for bad in ({'after_close': {'last_run_time': '23:00'}}, {'cadence': {'brief_time': '23:30'}},
                    {'runtime': {'brief_retry_minutes': [30, 105]}}):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, 'midnight'):
                save_overrides(self.db, bad)
        save_overrides(self.db, {'after_close': {'last_run_time': '22:59'}})
        save_overrides(self.db, {'after_close': {'last_run_time': '23:59'}, 'runtime': {'brief_retry_minutes': []}})

    def test_the_last_evening_run_is_always_at_its_time(self):
        for retry, runs in ((30, ['21:15', '21:45', '22:15']), (40, ['21:15', '21:55', '22:15'])):
            with self.subTest(retry=retry):
                save_overrides(self.db, {'cadence': {'after_close_time': '21:15'},
                                         'after_close': {'retry_minutes': retry}})
                self.assertEqual(load_settings(self.db).evening_runs(), runs)

    def test_cap_override_applies(self):
        save_overrides(self.db, {'llm': {'daily_usd_caps': {'annotate': 0.5}}})
        self.assertEqual(load_settings(self.db).llm.cap_for('annotate'), 0.5)

    def test_settings_are_frozen(self):
        with self.assertRaises(ValidationError):
            DEFAULTS.theme.min_events = 1


if __name__ == '__main__':
    unittest.main()

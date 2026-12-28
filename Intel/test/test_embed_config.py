import unittest

from pydantic import ValidationError

from intel.config import DEFAULTS, IntelSettings



class EmbedCfgDefaultsTest(unittest.TestCase):
    def test_item_vectors_are_kept_longer_than_any_window_reading_them(self):
        self.assertEqual(DEFAULTS.embed.item_retention_days, 60)
        short_windows = {'embed': {'centroid_days': 1}, 'theme': {'discover_window_days': 1,
                                                                  'basket_window_days': 1}}
        IntelSettings.model_validate({**short_windows, 'embed': {'centroid_days': 1,
                                                                 'item_retention_days': 3}})
        for longer in ({'embed': {'centroid_days': 3}}, {'theme': {'discover_window_days': 3}},
                       {'theme': {'basket_window_days': 3}}, {'story': {'window_hours': 72}}):
            merged = {k: {**short_windows.get(k, {}), **longer.get(k, {})}
                      for k in {*short_windows, *longer}}
            merged['embed'] = {**merged.get('embed', {}), 'item_retention_days': 3}
            with self.subTest(longer=longer), self.assertRaises(ValidationError):
                IntelSettings.model_validate(merged)


if __name__ == '__main__':
    unittest.main()

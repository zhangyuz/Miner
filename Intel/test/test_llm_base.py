import hashlib
import re
import unittest
from datetime import datetime

from anthropic import transform_schema

from intel.contracts import Annotation, Item
from intel.llm import base, prompts, schemas

NOW = datetime(2026, 12, 13, 15, 0)


def _item(**kw):
    fields = dict(item_id='x:1869000000000000001', kind='tweet', source_key='x:someone',
                  author='someone', published_at=datetime(2026, 12, 13, 14, 30),
                  fetched_at=datetime(2026, 12, 13, 14, 31), text='$NVDA guidance raised, $AMD flat',
                  tickers=['NVDA'])
    fields.update(kw)
    return Item(**fields)


def _out(**kw):
    fields = dict(lang='en', market_relevant=True, event_type='guidance', stance='bullish',
                  is_fact=True, breaking_candidate=False, summary_zh='英伟达上调指引。',
                  entities=['Nvidia', 'Nvidia', ' '],
                  tickers=[{'symbol': '$nvda', 'stance': 'bullish'},
                           {'symbol': 'NVDA', 'stance': None},
                           {'symbol': 'not a ticker', 'stance': None},
                           {'symbol': 'AMD', 'stance': 'neutral'}])
    fields.update(kw)
    return schemas.AnnotationOut.model_validate(fields)


class CustomIdTest(unittest.TestCase):
    WIRE = re.compile(r'^[a-zA-Z0-9_-]{1,64}$')

    def test_custom_id_roundtrip_and_alphabet(self):
        for item_id in ('x:1869000000000000001', 'yt:dQw4w9WgXcQ',
                        'rss:' + hashlib.sha1(b'guid').hexdigest(), 'x:1'):
            cid = base.encode_custom_id(item_id)
            self.assertRegex(cid, self.WIRE)
            self.assertEqual(base.decode_custom_id(cid), item_id)

    def test_decode_rejects_garbage(self):
        with self.assertRaises(ValueError):
            base.decode_custom_id('!!')


class PromptTest(unittest.TestCase):
    def test_prompts_have_no_volatile_parts(self):
        for text in (prompts.ANNOTATE_SYSTEM, prompts.SUMMARY_SYSTEM):
            self.assertNotIn('{', text)
            self.assertNotRegex(text, r'20\d\d-\d\d-\d\d')


class SchemaTest(unittest.TestCase):
    def test_schema_is_strict(self):
        schema = transform_schema(schemas.AnnotationOut)
        self.assertFalse(schema['additionalProperties'])
        self.assertEqual(set(schema['required']), set(schemas.AnnotationOut.model_fields))
        defs = schema['$defs']
        self.assertIn('guidance', defs['EventType']['enum'])
        self.assertIn('mixed', defs['Stance']['enum'])

    def test_to_annotation_maps_and_cleans(self):
        ann = schemas.to_annotation(_out(), model='claude-haiku-5-5', now=NOW)
        self.assertIsInstance(ann, Annotation)
        self.assertEqual([(t.symbol, t.source, t.stance) for t in ann.tickers],
                         [('NVDA', 'llm', 'bullish'), ('AMD', 'llm', 'neutral')])
        self.assertEqual(ann.entities, ['Nvidia'])
        self.assertEqual(ann.model, 'claude-haiku-5-5')
        self.assertEqual(ann.annotated_at, NOW)
        self.assertEqual(ann.event_type, 'guidance')


if __name__ == '__main__':
    unittest.main()

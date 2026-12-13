"""LLM layer shapes: purposes, custom_id codec, byte-stable prompts, annotation schema mapping."""
import hashlib
import re
import unittest
from datetime import datetime
from typing import get_args

from anthropic import transform_schema
from pydantic import ValidationError

from intel.config import PURPOSES
from intel.contracts import Annotation, Item
from intel.llm import base, prompts, schemas

NOW = datetime(2026, 12, 13, 15, 0)
# Changing ANNOTATE_SYSTEM invalidates every cached prefix; update this pin deliberately.
ANNOTATE_SYSTEM_SHA256 = '357d76f175e17d8e1b7877bde46ca1c78b3d15a92da13c9238f4a3337a010295'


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


class PurposeTest(unittest.TestCase):
    def test_purpose_literal_matches_config(self):
        self.assertEqual(set(get_args(base.Purpose)), set(PURPOSES))

    def test_outcomes(self):
        self.assertEqual({o.value for o in base.Outcome},
                         {'ok', 'refused', 'truncated', 'rate_limited', 'over_budget', 'failed',
                          'unavailable'})
        self.assertTrue(base.LlmResult(base.Outcome.OK, value=1).ok)
        self.assertFalse(base.LlmResult(base.Outcome.REFUSED).ok)


class CustomIdTest(unittest.TestCase):
    WIRE = re.compile(r'^[a-zA-Z0-9_-]{1,64}$')

    def test_custom_id_roundtrip_and_alphabet(self):
        for item_id in ('x:1869000000000000001', 'yt:dQw4w9WgXcQ',
                        'rss:' + hashlib.sha1(b'guid').hexdigest(), 'x:1'):
            cid = base.encode_custom_id(item_id)
            self.assertRegex(cid, self.WIRE)
            self.assertEqual(base.decode_custom_id(cid), item_id)

    def test_custom_id_too_long_is_none(self):
        self.assertIsNone(base.encode_custom_id('gdelt:' + 'a' * 60))

    def test_decode_rejects_garbage(self):
        with self.assertRaises(ValueError):
            base.decode_custom_id('!!')


class PromptTest(unittest.TestCase):
    def test_system_prompt_pinned(self):
        digest = hashlib.sha256(prompts.ANNOTATE_SYSTEM.encode()).hexdigest()
        self.assertEqual(digest, ANNOTATE_SYSTEM_SHA256)
        # Haiku 5.5 caches prefixes of >= 512 tokens; ~4 chars per token with margin.
        self.assertGreaterEqual(len(prompts.ANNOTATE_SYSTEM), 2400)

    def test_prompts_have_no_volatile_parts(self):
        for text in (prompts.ANNOTATE_SYSTEM, prompts.SUMMARY_SYSTEM):
            self.assertNotIn('{', text)
            self.assertNotRegex(text, r'20\d\d-\d\d-\d\d')

    def test_user_turn_carries_item_fields(self):
        text = prompts.annotate_user(_item(title='Headline'))
        for part in ('tweet', 'someone', '2026-12-13T14:30:00Z', 'Headline', 'NVDA',
                     '$NVDA guidance raised'):
            self.assertIn(part, text)
        self.assertEqual(text, prompts.annotate_user(_item(title='Headline')))

    def test_summarize_user_wraps_text(self):
        self.assertIn('long transcript', prompts.summarize_user('long transcript'))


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

    def test_summary_cut_to_280(self):
        ann = schemas.to_annotation(_out(summary_zh='长' * 300), model='m', now=NOW)
        self.assertEqual(len(ann.summary_zh), 280)

    def test_empty_summary_rejected(self):
        with self.assertRaises(ValueError):
            schemas.to_annotation(_out(summary_zh='  '), model='m', now=NOW)

    def test_bad_enum_rejected(self):
        with self.assertRaises(ValidationError):
            _out(event_type='gossip')


if __name__ == '__main__':
    unittest.main()

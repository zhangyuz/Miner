import unittest
from datetime import datetime

from anthropic import transform_schema

from intel.contracts import Annotation
from intel.process import annotation, videos

NOW = datetime(2026, 12, 13, 15, 0)


def _out(**kw):
    fields = dict(lang='en', market_relevant=True, event_type='guidance', stance='bullish',
                  is_fact=True, breaking_candidate=False, summary_zh='英伟达上调指引。',
                  entities=['Nvidia', 'Nvidia', ' '],
                  tickers=[{'symbol': '$nvda', 'stance': 'bullish'},
                           {'symbol': 'NVDA', 'stance': None},
                           {'symbol': 'not a ticker', 'stance': None},
                           {'symbol': 'AMD', 'stance': 'neutral'}], wrong_tickers=[])
    fields.update(kw)
    return annotation.AnnotationOut.model_validate(fields)


class PromptTest(unittest.TestCase):
    def test_prompts_have_no_volatile_parts(self):
        for text in (annotation.ANNOTATE_SYSTEM, videos.SYSTEM):
            self.assertNotIn('{', text)
            self.assertNotRegex(text, r'20\d\d-\d\d-\d\d')


class SchemaTest(unittest.TestCase):
    def test_schema_is_strict(self):
        schema = transform_schema(annotation.AnnotationOut)
        self.assertFalse(schema['additionalProperties'])
        self.assertEqual(set(schema['required']), set(annotation.AnnotationOut.model_fields))
        defs = schema['$defs']
        self.assertIn('guidance', defs['EventType']['enum'])
        self.assertIn('mixed', defs['Stance']['enum'])

    def test_to_annotation_maps_and_cleans(self):
        ann = annotation.to_annotation(_out(), model='claude-haiku-5-5', now=NOW)
        self.assertIsInstance(ann, Annotation)
        self.assertEqual([(t.symbol, t.source, t.stance) for t in ann.tickers],
                         [('NVDA', 'llm', 'bullish'), ('AMD', 'llm', 'neutral')])
        self.assertEqual(ann.entities, ['Nvidia'])
        self.assertEqual(ann.model, 'claude-haiku-5-5')
        self.assertEqual(ann.annotated_at, NOW)
        self.assertEqual(ann.event_type, 'guidance')


if __name__ == '__main__':
    unittest.main()

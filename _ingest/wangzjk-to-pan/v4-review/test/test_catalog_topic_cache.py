from copy import deepcopy
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from catalog_model import Library
from catalog_topic_cache import TopicCache, encode, projection_key, topic_cache


class CatalogTopicCacheTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temporary.cleanup)
        self.db = Path(temporary.name).resolve() / 'catalog.sqlite3'
        self.source = {'input_hash': 'a' * 64, 'title': '公众号写作与排版教学', 'paragraphs': [
            '课程讲解公众号定位、原创文章写作和排版，面向需要稳定产出图文内容的创作者。'],
            'excerpt': '公众号写作教学', 'coverage': 'complete'}
        self.reviewed = {'category': 'content', 'subcategory': '图文创作', 'platforms': [
            {'id': 'wechat_articles', 'role': 'use', 'text': '公众号定位'}]}
        self.row = {'title': self.source['title'], 'site_label': '来源', 'site_id': 'fixture',
                    'excerpt': self.source['excerpt'], 'source_categories': []}

    def render(self, source=None, reviewed=None, manual=False):
        row = deepcopy(self.row)
        source = self.source if source is None else source
        reviewed = self.reviewed if reviewed is None else reviewed
        Library.set_topics(row, source, reviewed, manual=manual)
        return row

    def test_fresh_process_cache_preserves_every_field_and_skips_topic_and_platform_computation(self):
        expected = self.render()
        with topic_cache(self.db) as first:
            self.assertEqual(self.render(), expected)
        self.assertEqual(first.stats['saved'], 1)
        with topic_cache(self.db) as second:
            with (patch('catalog_model.project_topic', side_effect=AssertionError('must reuse')),
                  patch('catalog_model.project_platforms', side_effect=AssertionError('must reuse'))):
                self.assertEqual(self.render(), expected)
        self.assertEqual(second.stats['hits'], 1)
        self.assertEqual(second.stats['saved'], 0)

    def test_text_manual_decision_and_rules_revision_each_invalidate_their_own_cache_key(self):
        with topic_cache(self.db):
            self.render()
        original_key = projection_key(self.source, self.reviewed, False, ())
        changed = deepcopy(self.source)
        changed['paragraphs'] = ['讲解淘宝店铺运营和商品上架。']
        self.assertNotEqual(original_key, projection_key(changed, self.reviewed, False, ()))
        self.assertNotEqual(original_key, projection_key(self.source, self.reviewed, True, ()))
        revised = {**self.reviewed, 'category': 'growth', 'subcategory': '私域运营'}
        self.assertNotEqual(original_key, projection_key(self.source, revised, False, ()))
        self.assertIsNone(TopicCache(self.db, ruleset='different-loaded-rules').get(original_key))
        with topic_cache(self.db) as current:
            actual = self.render(reviewed=revised, manual=True)
        self.assertEqual(actual['category'], 'growth')
        self.assertEqual(actual['subcategory'], '私域运营')
        self.assertEqual(current.stats['misses'], 1)

    def test_corrupt_or_semantically_invalid_cache_falls_back_without_touching_source_decisions(self):
        expected = self.render()
        with topic_cache(self.db):
            self.render()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE catalog_topic_cache SET result='broken'")
        with topic_cache(self.db) as current:
            self.assertEqual(self.render(), expected)
        self.assertEqual(current.stats['ignored_invalid'], 1)
        self.assertEqual(current.stats['misses'], 1)
        with closing(sqlite3.connect(self.db)) as db, db:
            row = db.execute('SELECT result FROM catalog_topic_cache').fetchone()
            invalid = json.loads(row[0])
            invalid['platforms'] = [{'id': 'unregistered', 'label': 'fabricated'}]
            raw = encode(invalid)
            db.execute('UPDATE catalog_topic_cache SET result=?,result_sha256=?',
                       (raw, sha256(raw.encode()).hexdigest()))
        with topic_cache(self.db) as current:
            self.assertEqual(self.render(), expected)
        self.assertEqual(current.stats['misses'], 1)
        self.assertEqual(self.reviewed['category'], 'content')

    def test_readonly_or_unavailable_cache_keeps_the_original_computation_available(self):
        cache = TopicCache(self.db)
        cache.database = Path(self.db.parent / 'missing-parent/cache.sqlite3')
        value = self.render()
        fields = {k: v for k, v in value.items() if k in {
            'category', 'category_label', 'subcategory', 'secondary_category',
            'business_category', 'business_category_label', 'platforms'}}
        cache.remember('f' * 64, fields)
        cache.flush()
        self.assertTrue(cache.stats['unavailable'])
        self.assertEqual(self.render(), value)

    def test_delayed_cache_import_uses_loaded_rules_and_separates_the_new_process(self):
        root = self.db.parent
        source = Path(__file__).resolve().parents[1]
        for name in ('catalog_model.py', 'catalog_topic_cache.py', 'catalog_topics.py',
                     'catalog_topic_refinement.py', 'catalog_platforms.py'):
            shutil.copyfile(source / name, root / name)
        script = root / 'probe.py'
        script.write_text('''
import json, sys
from pathlib import Path
root = Path(__file__).parent
import workspace_paths
workspace_paths.path_bindings = lambda **kw: {'version_id':'fixture', 'paths':{'catalog_data':str(root/'data')}}
mode = sys.argv[1]
if mode == 'cache-before-model':
    import catalog_topic_cache
import catalog_model as model
source = {'input_hash':'a'*64, 'title':'公众号写作与排版教学', 'paragraphs':['讲解公众号原创文章写作和排版。'], 'excerpt':'写作教学', 'coverage':'complete'}
def render():
    row = {'title':source['title'], 'site_label':'fixture', 'site_id':'fixture', 'excerpt':'写作教学', 'source_categories':[]}
    model.Library.set_topics(row, source, {})
    return row
if mode == 'old-loaded':
    with (root/'catalog_topics.py').open('a', encoding='utf-8') as stream:
        stream.write('\\n\\ndef project_topic(*args, **kwargs):\\n    return "growth", "私域运营"\\n')
from catalog_topic_cache import topic_cache
expected = render()
with topic_cache(root/'cache.sqlite3') as cache:
    actual = render()
print(json.dumps({'ruleset':cache.ruleset, 'expected':expected, 'actual':actual, 'stats':cache.stats}, ensure_ascii=False))
''', encoding='utf-8')
        env = {**os.environ, 'PYTHONPATH': os.pathsep.join([str(root), str(source)]),
               'PYTHONDONTWRITEBYTECODE': '1', 'TEMP': str(root), 'TMP': str(root)}
        results = []
        for mode in ('old-loaded', 'new-process', 'new-repeat', 'cache-before-model'):
            process = subprocess.run([sys.executable, '-B', '-X', 'utf8', str(script), mode],
                                     cwd=root, env=env, capture_output=True, text=True, encoding='utf-8', timeout=30)
            self.assertEqual(process.returncode, 0, process.stderr)
            value = json.loads(process.stdout)
            self.assertEqual(value['actual'], value['expected'])
            results.append(value)
        old, new, repeat, early = results
        self.assertNotEqual(old['actual']['category'], new['actual']['category'])
        self.assertNotEqual(old['ruleset'], new['ruleset'])
        self.assertEqual(new['stats']['misses'], 1)
        for later in (repeat, early):
            self.assertEqual(later['ruleset'], new['ruleset'])
            self.assertEqual(later['stats']['hits'], 1)

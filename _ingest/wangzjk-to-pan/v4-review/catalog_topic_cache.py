"""Disposable topic projections, pinned to their actual inputs and loaded rules."""
from contextlib import closing, contextmanager
from contextvars import ContextVar
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import sys
from types import CodeType, FunctionType, ModuleType

from catalog_platforms import PLATFORMS
from catalog_topics import BUSINESS_CATEGORIES, CATEGORIES

FIELDS = frozenset({'category', 'category_label', 'subcategory', 'secondary_category',
                    'business_category', 'business_category_label', 'platforms'})
ACTIVE = ContextVar('worldanalysis_topic_projection_cache', default=None)
MAX_RECORD_BYTES = 16_384
MAX_ROWS = 50_000
MAX_TOTAL_ROWS = 100_000


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def loaded_value(value):
    """Fingerprint executable code and rule data, independent of disk updates or checkout paths."""
    if isinstance(value, CodeType):
        return ['code', value.co_code.hex(), value.co_exceptiontable.hex(), value.co_argcount,
                value.co_posonlyargcount, value.co_kwonlyargcount, value.co_flags,
                value.co_names, value.co_varnames, value.co_freevars, value.co_cellvars,
                [loaded_value(v) for v in value.co_consts]]
    if isinstance(value, re.Pattern):
        return ['regex', value.pattern, value.flags]
    if isinstance(value, dict):
        return ['dict', sorted([[loaded_value(k), loaded_value(v)] for k, v in value.items()], key=encode)]
    if isinstance(value, (tuple, list, set, frozenset)):
        members = [loaded_value(v) for v in value]
        return [type(value).__name__, sorted(members, key=encode) if isinstance(value, (set, frozenset)) else members]
    if isinstance(value, bytes):
        return ['bytes', value.hex()]
    if isinstance(value, slice):
        return ['slice', loaded_value(value.start), loaded_value(value.stop), loaded_value(value.step)]
    if value is Ellipsis:
        return ['ellipsis']
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    raise TypeError('Unsupported loaded rule value')


def loaded_function(function):
    function = getattr(function, '__wrapped__', function)
    if not isinstance(function, FunctionType):
        raise TypeError('Unsupported loaded rule function')
    return [loaded_value(function.__code__), loaded_value(function.__defaults__),
            loaded_value(function.__kwdefaults__)]


def loaded_ruleset():
    import catalog_platforms
    import catalog_topic_refinement
    import catalog_topics
    result = ['catalog-topic-projection-v2-loaded-code', sys.implementation.cache_tag]
    for module in (catalog_topics, catalog_topic_refinement, catalog_platforms):
        values = []
        for name, value in sorted(vars(module).items()):
            if name.startswith('__') or isinstance(value, ModuleType):
                continue
            function = getattr(value, '__wrapped__', value)
            if callable(value):
                if isinstance(function, FunctionType) and function.__module__ == module.__name__:
                    values.append([name, loaded_function(function)])
            else:
                values.append([name, loaded_value(value)])
        result.append([module.__name__, values])
    model = sys.modules.get('catalog_model')
    if model and hasattr(model, 'Library'):
        result.append([loaded_function(function) for function in (
            model.Library.set_topics, model.project_topic, model.displayed_secondary_topic,
            model.business_topic, model.project_platforms, model.norm)])
        result.append(loaded_value([model.TAXONOMY, model.PLATFORM_LABELS, model.BUSINESS_CATEGORIES]))
    return sha256(encode(result).encode()).hexdigest()


# A diagnostic snapshot of the actually loaded rules. Contexts recapture at their
# boundary, so importing this module before catalog_model cannot freeze an incomplete key.
try:
    RULESET = loaded_ruleset()
except (TypeError, ValueError):
    RULESET = None


def projection_key(source, reviewed, manual, repository_links):
    # Hash the used text itself as well as the producer identity; never trust a title or supplied hash alone.
    return sha256(encode([source.get('input_hash'), source['title'], source['paragraphs'], source['excerpt'],
                          source['coverage'], reviewed, manual, repository_links]).encode()).hexdigest()


def valid_fields(value):
    if not isinstance(value, dict) or value.keys() != FIELDS:
        return False
    category = value['category']
    secondary = value['secondary_category']
    business = value['business_category']
    if (category not in ('', *CATEGORIES) or secondary not in ('', *CATEGORIES)
            or value['category_label'] != CATEGORIES.get(category, ('', ()))[0]
            or value['subcategory'] not in ('', *CATEGORIES.get(category, ('', ()))[1])
            or business not in ('', *BUSINESS_CATEGORIES)
            or value['business_category_label'] != BUSINESS_CATEGORIES.get(business, '')):
        return False
    platforms = value['platforms']
    return (isinstance(platforms, list) and len(platforms) <= len(PLATFORMS)
            and all(isinstance(p, dict) and p.keys() == {'id', 'label'}
                    and p['id'] in PLATFORMS and p['label'] == PLATFORMS[p['id']] for p in platforms)
            and len({p['id'] for p in platforms}) == len(platforms))


class TopicCache:
    def __init__(self, database, *, ruleset=RULESET):
        self.database = Path(database).absolute()
        self.ruleset = ruleset
        self.saved = {}
        self.pending = {}
        self.stats = {'hits': 0, 'misses': 0, 'saved': 0, 'ignored_invalid': 0, 'unavailable': False}
        if ruleset is None:
            self.stats['unavailable'] = True
            return
        try:
            if self.database.resolve() != self.database or self.database.is_symlink():
                raise ValueError('Unbound derived cache')
            if self.database.is_file():
                with closing(sqlite3.connect(self.database.as_uri() + '?mode=ro', uri=True, timeout=1)) as db, db:
                    present = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='catalog_topic_cache'").fetchone()
                    if present:
                        for key, raw, digest in db.execute(
                                'SELECT input_key,result,result_sha256 FROM catalog_topic_cache WHERE ruleset=? ORDER BY rowid DESC LIMIT ?',
                                (ruleset, MAX_ROWS)):
                            if (isinstance(key, str) and isinstance(raw, str) and isinstance(digest, str)
                                    and len(raw.encode('utf8')) <= MAX_RECORD_BYTES
                                    and sha256(raw.encode()).hexdigest() == digest):
                                self.saved[key] = raw
                            else:
                                self.stats['ignored_invalid'] += 1
        except (OSError, sqlite3.Error, ValueError):
            self.stats['unavailable'] = True

    def get(self, key):
        raw = self.pending.get(key) or self.saved.get(key)
        try:
            value = json.loads(raw) if raw is not None else None
            if valid_fields(value):
                self.stats['hits'] += 1
                return value
        except (TypeError, ValueError, RecursionError):
            pass
        self.stats['misses'] += 1
        return None

    def remember(self, key, fields):
        if not valid_fields(fields):
            self.stats['ignored_invalid'] += 1
            return
        raw = encode(fields)
        if len(raw.encode()) <= MAX_RECORD_BYTES and len(self.pending) < MAX_ROWS:
            self.pending[key] = raw

    def flush(self):
        if not self.pending or self.stats['unavailable']:
            return
        try:
            if self.database.resolve() != self.database or self.database.is_symlink():
                raise ValueError('Unbound derived cache')
            with closing(sqlite3.connect(self.database, timeout=1)) as db, db:
                db.execute('''CREATE TABLE IF NOT EXISTS catalog_topic_cache (
                    ruleset TEXT NOT NULL, input_key TEXT NOT NULL, result TEXT NOT NULL,
                    result_sha256 TEXT NOT NULL, PRIMARY KEY(ruleset,input_key))''')
                db.executemany('INSERT OR REPLACE INTO catalog_topic_cache VALUES(?,?,?,?)',
                               ((self.ruleset, key, raw, sha256(raw.encode()).hexdigest())
                                for key, raw in self.pending.items()))
                db.execute('DELETE FROM catalog_topic_cache WHERE rowid NOT IN '
                           '(SELECT rowid FROM catalog_topic_cache ORDER BY rowid DESC LIMIT ?)',
                           (MAX_TOTAL_ROWS,))
            self.stats['saved'] = len(self.pending)
        except (OSError, sqlite3.Error, ValueError):
            # Cache failure cannot remove a source, alter a decision or prevent ordinary reading.
            self.stats['unavailable'] = True


@contextmanager
def topic_cache(database):
    try:
        ruleset = loaded_ruleset()
    except (TypeError, ValueError):
        # Unknown future rule data must not block reading or be cached under a guessed identity.
        cache = TopicCache(database, ruleset=None)
    else:
        cache = TopicCache(database, ruleset=ruleset)
    token = ACTIVE.set(cache)
    try:
        yield cache
    except BaseException:
        raise
    else:
        cache.flush()
    finally:
        ACTIVE.reset(token)

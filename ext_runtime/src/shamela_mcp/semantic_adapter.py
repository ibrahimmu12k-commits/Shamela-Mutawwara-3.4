"""Read-only book-scoped semantic search adapter reusing Shamela 3.3/3.4 thesaurus & BM25+proximity rules.

Strictly isolated:
  - Never modifies semantic_engine.py, semantic_thesaurus.py, or layers_store.py.
  - Never imports Qt or puts Python 3.7 extension directories on sys.path.
  - Never instantiates LayersStore().
  - Reads pages/titles exclusively via ShamelaReadOnlyEngine + zero-write read_db.
"""
from collections import Counter, defaultdict
from functools import lru_cache
import html
import importlib.util
import math
from pathlib import Path
import re
import threading
import time

from .pagination import Cursor, encode
from .readiness import require
from .security import Fault, check

_THESAURUS_LOCK = threading.Lock()
_THESAURUS_MOD = None
_NO_ROOT_SET = None
_NORM_CACHE = {}

_TOKEN_RE = re.compile(r'[\u0610-\u061a\u0621-\u065f\u0660-\u0669\u0670-\u06d3\u06d6-\u06ed0-9]+')
_QUERY_RE = re.compile(r'([+-]?)("[^"]+"|«[^»]+»|[^\s|/]+|[|/])')
_TAG_B_RE = re.compile(r'</?b>')


def _load_thesaurus(home):
    global _THESAURUS_MOD, _NO_ROOT_SET
    if _THESAURUS_MOD is not None:
        return _THESAURUS_MOD
    with _THESAURUS_LOCK:
        if _THESAURUS_MOD is not None:
            return _THESAURUS_MOD
        th_path = Path(home).resolve() / 'app' / 'win' / '64' / '112' / 'lib' / 'shamela_ext' / 'semantic_thesaurus.py'
        check(th_path.is_file(), 'RUNTIME_MISSING')
        spec = importlib.util.spec_from_file_location('_shamela_mcp_thesaurus_ro', th_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _NO_ROOT_SET = mod.STOP_WORDS | {'الله', 'اله', 'علي', 'الي', 'ابن', 'بن', 'كان', 'كون'}
        _THESAURUS_MOD = mod
        return mod


def _fast_norm(th, word):
    cached = _NORM_CACHE.get(word)
    if cached is not None:
        return cached
    val = th.normalize_arabic(word)
    if len(_NORM_CACHE) < 120000:
        _NORM_CACHE[word] = val
    return val


@lru_cache(maxsize=60000)
def _roots(home_str, word):
    th = _load_thesaurus(home_str)
    no_root = th.STOP_WORDS | {'الله', 'اله', 'علي', 'الي', 'ابن', 'بن', 'كان', 'كون'}
    if len(word) < 3 or word in no_root:
        return frozenset()
    import jpype

    if not jpype.isJVMStarted():
        return frozenset()
    roots = jpype.JClass('ws.shamela.RootsFst').roots(word)
    values = {th.normalize_arabic(w) for w in str(roots or '').split()}
    values = {w for w in values if len(w) >= 3 and w not in no_root}
    return frozenset(values) if len(values) <= 3 else frozenset()


@lru_cache(maxsize=60000)
def _forms(home_str, word):
    th = _load_thesaurus(home_str)
    base = th.strip_light_affixes(word)
    values = {word, base}
    for w in (base, word):
        for ending in ('ات', 'ان', 'ون', 'ين', 'يه', 'يون', 'يات', 'ي'):
            if w.endswith(ending) and len(w) >= 3 + len(ending):
                values.add(w[:-len(ending)])
        if len(w) >= 5 and w[0] in 'وفبكل':
            values.add(w[1:])
    return values


def _compile_query(th, raw):
    groups = [[]]
    for sign, value in _QUERY_RE.findall(raw):
        if value in ('أو', 'او', '|', '/'):
            if groups[-1]:
                groups.append([])
            continue
        exact = value.startswith(('"', '«'))
        key = th.normalize_arabic(value)
        if not key:
            continue
        patterns = {}
        if '*' in value and not exact:
            parts = [re.escape(th.normalize_arabic(v)) for v in value.split('*')]
            check(len(parts) <= 6, 'QUERY_TOO_COMPLEX')
            pattern = r'\S*'.join(parts)
            patterns[pattern] = 1.0
        else:
            patterns[re.escape(key)] = 1.0
        morph = not exact and '*' not in value and sign != '-' and key not in th.STOP_WORDS
        if morph:
            direct, related = th.lookup_semantic_expansions(key)
            for terms, weight in ((direct, 0.81), (related, 0.52)):
                for term, _label in terms:
                    patterns.setdefault(re.escape(term), weight)
            for term, weight in th.PHRASE_EQUIVALENTS.get(key, ()):
                patterns.setdefault(re.escape(th.normalize_arabic(term)), weight)
        groups[-1].append(
            (
                sign,
                key,
                morph,
                [(re.compile(r'(?<!\S)' + p + r'(?!\S)'), weight) for p, weight in patterns.items()],
            )
        )
    compiled = [g for g in groups if any(v[0] != '-' for v in g)]
    check(len(compiled) <= 12 and sum(len(g) for g in compiled) <= 32, 'QUERY_TOO_COMPLEX')
    return compiled


def _match_page(home_str, th, content, groups, should_stop):
    no_root = _NO_ROOT_SET
    tokens, spans = [], []
    for m in _TOKEN_RE.finditer(content):
        n = _fast_norm(th, m.group())
        if n:
            tokens.append(n)
            spans.append(m.span())
    if not tokens:
        return None
    joined = ' '.join(tokens)
    offsets, end, pos = {}, {}, 0
    unique_positions = None
    for i, token in enumerate(tokens):
        offsets[pos] = i
        pos += len(token)
        end[pos] = i
        pos += 1
    matches = {}
    for group in groups:
        hits = {}
        valid = True
        significant = any(sign != '-' and key not in th.STOP_WORDS for sign, key, _, _ in group)
        for sign, key, morph, patterns in group:
            if not sign and significant and key in th.STOP_WORDS:
                continue
            found = {}
            for pattern, weight in patterns:
                for m in pattern.finditer(joined):
                    found.setdefault(offsets[m.start()], (end[m.end()], weight))
            if morph:
                if unique_positions is None:
                    unique_positions = defaultdict(list)
                    for idx, tok in enumerate(tokens):
                        if tok not in no_root:
                            unique_positions[tok].append(idx)
                forms = _forms(home_str, key)
                roots = _roots(home_str, key) | _roots(home_str, th.strip_light_affixes(key))
                step = 0
                for tok, idx_list in unique_positions.items():
                    step += 1
                    if step % 64 == 0 and should_stop():
                        return None
                    if forms.intersection(_forms(home_str, tok)):
                        for idx in idx_list:
                            if idx not in found:
                                found[idx] = (idx, 0.88)
                    elif roots and roots.intersection(_roots(home_str, tok)):
                        for idx in idx_list:
                            if idx not in found:
                                found[idx] = (idx, 0.7)
            if (sign == '-' and found) or (sign == '+' and not found):
                valid = False
                break
            if found:
                hits[key] = found
        if valid:
            matches.update(hits)
    if not matches:
        return None
    evidence = sorted((i, j, key) for key, found in matches.items() for i, (j, _) in found.items())
    counts = Counter()
    left, best = 0, len(tokens) + 1
    for i, j, key in evidence:
        counts[key] += 1
        while len(counts) == len(matches):
            best = min(best, j - evidence[left][0] + 1)
            first = evidence[left][2]
            counts[first] -= 1
            if not counts[first]:
                del counts[first]
            left += 1
    ranges = sorted(set((spans[i][0], spans[j][1]) for i, j, _ in evidence))
    excerpts = []
    last = 0
    for start, finish in ranges:
        if start < last:
            continue
        cursor = max(last, start - 65)
        limit = min(len(content), finish + 95)
        pieces = []
        for a, b in ranges:
            if a >= limit:
                break
            if a < cursor:
                continue
            pieces.extend([html.escape(content[cursor:a]), '<b>', html.escape(content[a:b]), '</b>'])
            cursor = b
        last = max(limit, cursor)
        pieces.append(html.escape(content[cursor:last]))
        excerpts.append(''.join(pieces).strip())
        if len(excerpts) == 3:
            break
    tf = {key: sum(weight for _, weight in hits.values()) for key, hits in matches.items()}
    return tf, best, len(ranges), ' … '.join(excerpts)


def html_snippet_to_safe_text(snippet_html, max_chars=360):
    """Convert semantic_engine HTML snippet into safe plain text without HTML tags."""
    plain = html.unescape(_TAG_B_RE.sub('', str(snippet_html or '')))
    plain = re.sub(r'\s+', ' ', plain).strip()
    if len(plain) > max_chars:
        return plain[: max_chars - 1].rstrip() + '…'
    return plain


def _iter_lucene_book_docs(reader, bid, should_stop):
    if reader is None:
        return
    from jpype import JClass as J

    query = J('org.apache.lucene.search.TermQuery')(J('org.apache.lucene.index.Term')('book_key', str(bid)))
    searcher = J('org.apache.lucene.search.IndexSearcher')(reader)
    fields = searcher.storedFields()
    after = None
    while not should_stop():
        batch = searcher.searchAfter(after, query, 512).scoreDocs
        if not len(batch):
            break
        for sd in batch:
            if should_stop():
                return
            doc = fields.document(sd.doc)
            prefix, _, number = str(doc.get('id') or '').partition('-')
            if prefix == str(bid) and number.isdigit():
                yield int(number), str(doc.get('body') or ''), str(doc.get('foot') or '')
        after = batch[-1]


def _iter_book_pages_readonly(engine, readers, b, should_stop):
    """Yield (pid, part, printed_num, chapter, combined_text) identically to semantic_engine._pages,
    using ONLY engine.book_db(), engine.layers(), and leased Lucene readers (zero writes, no LayersStore).
    """
    bid = int(b['book_id'])
    labels, fallback, titles, toc = {}, {}, {}, {}

    with engine.book_db(bid) as db:
        for pid, part, printed in db.execute('SELECT id, part, page FROM page ORDER BY id'):
            labels[pid] = (str(part or ''), printed or pid)
        cols = {row[1] for row in db.execute('PRAGMA table_info(page)')}
        if 'body' in cols:
            foot_expr = 'foot' if 'foot' in cols else "''"
            for i, body_col, foot_col in db.execute(f'SELECT id, body, {foot_expr} FROM page'):
                fallback[i] = (body_col or '', foot_col or '')
        if db.execute('PRAGMA table_info(title)').fetchone():
            toc = dict(db.execute('SELECT id, page FROM title ORDER BY page, id'))

    if b.get('src'):
        uid = b['src']['book_uid']
        with engine.layers() as db:
            for pid, body_r, foot_r, part_r, printed_r in db.execute(
                'SELECT page_no, rendered_body, rendered_foot, part_label, printed_label '
                'FROM layer4_rendered_pages WHERE book_uid=? ORDER BY page_no',
                (uid,),
            ):
                fallback[pid] = (body_r or '', foot_r or '')
                labels.setdefault(pid, (str(part_r or ''), printed_r or pid))
            for tid, title_txt, target_p in db.execute(
                'SELECT entry_order, title_text, page_no FROM book_toc_entries WHERE book_uid=? ORDER BY entry_order',
                (uid,),
            ):
                titles[tid] = title_txt or ''
                toc.setdefault(tid, target_p)

    if readers[1] is not None:
        for tid, title_txt, _ in _iter_lucene_book_docs(readers[1], bid, should_stop):
            titles[tid] = title_txt

    chapters, headings, current = {}, defaultdict(list), ''
    for tid, pid in sorted(toc.items(), key=lambda item: (item[1], item[0])):
        if titles.get(tid):
            headings[pid].append(titles[tid])
    for pid in sorted(labels):
        if headings[pid]:
            current = headings[pid][-1]
        chapters[pid] = current

    def build_row(pid, body_txt, foot_txt):
        part, num = labels.get(pid, ('', pid))
        combined = '\n'.join(filter(None, headings[pid] + [body_txt, foot_txt]))
        return pid, part, num, chapters.get(pid, ''), combined

    seen = set()
    for pid, body_txt, foot_txt in _iter_lucene_book_docs(readers[0], bid, should_stop):
        if pid in seen or (labels and pid not in labels):
            continue
        seen.add(pid)
        fb_body, fb_foot = fallback.get(pid, ('', ''))
        yield build_row(pid, body_txt or fb_body, foot_txt or fb_foot)

    for pid in sorted((set(labels) | set(fallback)) - seen):
        if should_stop():
            return
        yield build_row(pid, *fallback.get(pid, ('', '')))


def search_semantic_book(engine, readers, books, ready, policy, gen, refs, args, cancel, timeout_sec=45.0):
    """Execute book-scoped semantic search with policy, readiness, 45s timeout, cancellation, and signed cursor."""
    bid = int(args['book_id'])
    raw_query = str(args['query'])
    limit = int(args.get('limit', 15))
    snippet_chars = int(args.get('snippet_chars', 360))

    b = require(books, bid, ready=True)
    cur = Cursor('search_semantic', args, [bid], policy, gen)

    th = _load_thesaurus(engine.home)
    groups = _compile_query(th, raw_query)
    check(bool(groups), 'NO_SEARCHABLE_TERMS')
    concepts_summary = ' • '.join(
        dict.fromkeys(key for group in groups for sign, key, _, _ in group if sign != '-')
    )

    deadline = time.monotonic() + float(timeout_sec)
    timed_out = False

    def should_stop():
        nonlocal timed_out
        if cancel.is_set():
            return True
        if time.monotonic() > deadline:
            timed_out = True
            return True
        return False

    home_str = str(engine.home)
    scored_rows = []
    df = Counter()
    n = 0
    total_length = 0

    check(not cancel.is_set(), 'CANCELLED')
    for pid, _part, _num, chapter, content in _iter_book_pages_readonly(engine, readers, b, should_stop):
        if cancel.is_set():
            raise Fault('CANCELLED')
        if timed_out:
            break
        size = max(1, len(content.split()))
        n += 1
        total_length += size
        hit = _match_page(home_str, th, content, groups, should_stop)
        if cancel.is_set():
            raise Fault('CANCELLED')
        if timed_out:
            break
        if not hit:
            continue
        tf, width, count, snippet_html = hit
        df.update(tf.keys())
        scored_rows.append(
            {
                'page_id': pid,
                'chapter': chapter,
                'evidence': count,
                'snippet_html': snippet_html,
                'matched_concepts': '، '.join(tf),
                'stats': (tf, width, size),
            }
        )
    check(not cancel.is_set(), 'CANCELLED')

    for row in scored_rows:
        tf, width, size = row.pop('stats')
        score = 0.0
        for word, freq in tf.items():
            idf = math.log(1.0 + (n - df[word] + 0.5) / (df[word] + 0.5))
            score += idf * freq * 2.2 / (freq + 1.2 * (0.25 + 0.75 * size * n / max(1, total_length)))
        row['score'] = score * (1.0 + len(tf) / (width + 2.0) + min(0.5, row['evidence'] * 4.0 / size))

    scored_rows.sort(key=lambda r: (-r['score'], r['page_id']))
    top_score = scored_rows[0]['score'] if scored_rows else 1.0
    for rank, r in enumerate(scored_rows, 1):
        r['rank'] = rank
        r['relevance_pct'] = max(1, round(100.0 * r['score'] / top_score)) if top_score > 0 else 1

    start_idx = cur.doc + 1
    selected_raw = []
    byte_cost = 0
    for item in scored_rows[start_idx : start_idx + limit]:
        excerpt_txt = html_snippet_to_safe_text(item['snippet_html'], max_chars=snippet_chars)
        entry = {
            'rank': item['rank'],
            'book_id': bid,
            'page_id': item['page_id'],
            'relevance_pct': int(item['relevance_pct']),
            'evidence_count': int(item['evidence']),
            'matched_concepts': item['matched_concepts'],
            'excerpt': excerpt_txt,
        }
        est = len(encode(entry)) + 650
        if selected_raw and byte_cost + est > 90000:
            break
        selected_raw.append((entry, item['chapter']))
        byte_cost += est

    end_idx = start_idx + len(selected_raw)
    has_more = end_idx < len(scored_rows)

    meta_map = refs.meta.read(b, [e['page_id'] for e, _ in selected_raw]) if selected_raw else {}
    final_hits = []
    for entry, chapter_hint in selected_raw:
        pid = entry['page_id']
        entry['citation'] = refs.cite(b, meta_map[pid], heading=chapter_hint)
        final_hits.append(entry)

    if timed_out:
        cov_status = 'partial_timeout'
        next_cur = cur.token(end_idx - 1, hits=end_idx) if (has_more and selected_raw) else None
        is_complete = False
        relation = 'lower_bound'
    elif has_more:
        cov_status = 'partial_has_more'
        next_cur = cur.token(end_idx - 1, hits=end_idx)
        is_complete = False
        relation = 'exact'
    else:
        cov_status = 'complete'
        next_cur = None
        is_complete = True
        relation = 'exact'

    return {
        'book_id': bid,
        'query': raw_query,
        'concepts_summary': concepts_summary,
        'coverage': {
            'status': cov_status,
            'scope_books': 1,
            'searched_books': 1,
            'excluded_books': 0,
            'returned_hits': len(final_hits),
            'total_hits': len(scored_rows),
            'total_hits_relation': relation,
            'is_complete': is_complete,
            'next_cursor': next_cur,
            'truncated': not is_complete,
        },
        'results': final_hits,
    }

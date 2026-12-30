# -*- coding: utf-8 -*-
"""Book-local Arabic search over Lucene stored text, titles and rendered pages."""
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from functools import lru_cache
import html
import json
import math
from pathlib import Path
import re
import sqlite3
import time

from shamela_ext.semantic_thesaurus import (
    normalize_arabic, strip_light_affixes, STOP_WORDS,
    lookup_semantic_expansions, PHRASE_EQUIVALENTS,
)

_TOKEN = re.compile(r"[\u0610-\u061a\u0621-\u065f\u0660-\u0669\u0670-\u06d3\u06d6-\u06ed0-9]+")
_QUERY = re.compile(r'([+-]?)("[^"]+"|«[^»]+»|[^\s|/]+|[|/])')
_NO_ROOT = STOP_WORDS | {"الله", "اله", "علي", "الي", "ابن", "بن", "كان", "كون"}


@lru_cache(maxsize=60000)
def _roots(word):
    if len(word) < 3 or word in _NO_ROOT:
        return frozenset()
    import jpype
    if not jpype.isJVMStarted():
        return frozenset()
    roots = jpype.JClass("ws.shamela.RootsFst").roots(word)
    values = {normalize_arabic(w) for w in str(roots or "").split()}
    values = {w for w in values if len(w) >= 3 and w not in _NO_ROOT}
    return frozenset(values) if len(values) <= 3 else frozenset()


@lru_cache(maxsize=60000)
def _forms(word):
    base = strip_light_affixes(word)
    values = {word, base}
    for w in (base, word):
        for ending in ("ات", "ان", "ون", "ين", "يه", "يون", "يات", "ي"):
            if w.endswith(ending) and len(w) >= 3 + len(ending):
                values.add(w[:-len(ending)])
        if len(w) >= 5 and w[0] in "وفبكل":
            values.add(w[1:])
    return values


def _compile(raw):
    groups = [[]]
    for sign, value in _QUERY.findall(raw):
        if value in ("أو", "او", "|", "/"):
            if groups[-1]:
                groups.append([])
            continue
        exact = value.startswith(('"', '«'))
        key = normalize_arabic(value)
        if not key:
            continue
        patterns = {}
        if "*" in value and not exact:
            pattern = r"\S*".join(re.escape(normalize_arabic(v)) for v in value.split("*"))
            patterns[pattern] = 1.0
        else:
            patterns[re.escape(key)] = 1.0
        morph = not exact and "*" not in value and sign != "-" and key not in STOP_WORDS
        if morph:
            direct, related = lookup_semantic_expansions(key)
            for terms, weight in ((direct, .81), (related, .52)):
                for term, label in terms:
                    patterns.setdefault(re.escape(term), weight)
            for term, weight in PHRASE_EQUIVALENTS.get(key, ()):
                patterns.setdefault(re.escape(normalize_arabic(term)), weight)
        groups[-1].append((sign, key, morph, [(re.compile(r"(?<!\S)" + p + r"(?!\S)"), weight)
                                              for p, weight in patterns.items()]))
    return [g for g in groups if any(v[0] != "-" for v in g)]


def _match(content, groups, cancelled):
    tokens, spans = [], []
    for m in _TOKEN.finditer(content):
        n = normalize_arabic(m.group())
        if n:
            tokens.append(n)
            spans.append(m.span())
    if not tokens:
        return None
    joined = " ".join(tokens)
    offsets, end, pos = {}, {}, 0
    for i, token in enumerate(tokens):
        offsets[pos] = i
        pos += len(token)
        end[pos] = i
        pos += 1
    matches = {}
    for group in groups:
        hits = {}
        valid = True
        significant = any(sign != "-" and key not in STOP_WORDS for sign,key,_,_ in group)
        for sign, key, morph, patterns in group:
            if not sign and significant and key in STOP_WORDS:
                continue
            found = {}
            for pattern, weight in patterns:
                for m in pattern.finditer(joined):
                    found.setdefault(offsets[m.start()], (end[m.end()], weight))
            if morph:
                forms = _forms(key)
                roots = _roots(key) | _roots(strip_light_affixes(key))
                for i, token in enumerate(tokens):
                    if i % 128 == 0 and cancelled():
                        return None
                    if i in found or token in _NO_ROOT:
                        continue
                    if forms.intersection(_forms(token)):
                        found[i] = (i, .88)
                    elif roots and roots.intersection(_roots(token)):
                        found[i] = (i, .7)
            if (sign == "-" and found) or (sign == "+" and not found):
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
            pieces.extend([html.escape(content[cursor:a]), "<b>", html.escape(content[a:b]), "</b>"])
            cursor = b
        last = max(limit, cursor)
        pieces.append(html.escape(content[cursor:last]))
        excerpts.append("".join(pieces).strip())
        if len(excerpts) == 3:
            break
    tf = {key: sum(weight for _, weight in hits.values()) for key, hits in matches.items()}
    return tf, best, len(ranges), " … ".join(excerpts)


@contextmanager
def _lease(home, name):
    if home is None:
        import engine
        with engine.Index.lease(name) as searcher:
            yield searcher
    else:
        import jpype
        j = jpype.JClass
        path = j("java.nio.file.Paths").get(str(Path(home) / "database" / "store" / name))
        with closing(j("org.apache.lucene.store.FSDirectory").open(path)) as directory:
            with closing(j("org.apache.lucene.index.DirectoryReader").open(directory)) as reader:
                yield j("org.apache.lucene.search.IndexSearcher")(reader)


def _documents(home, name, bid, cancelled):
    import jpype
    j = jpype.JClass
    query = j("org.apache.lucene.search.TermQuery")(j("org.apache.lucene.index.Term")("book_key", str(bid)))
    with _lease(home, name) as searcher:
        fields = searcher.storedFields()
        after = None
        while not cancelled():
            batch = searcher.searchAfter(after, query, 512).scoreDocs
            if not len(batch):
                break
            for sd in batch:
                if cancelled():
                    return
                doc = fields.document(sd.doc)
                prefix, _, number = str(doc.get("id")).partition("-")
                if prefix == str(bid) and number.isdigit():
                    yield int(number), str(doc.get("body") or ""), str(doc.get("foot") or "")
            after = batch[-1]


def _read_db(path):
    return sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)


def _pages(bid, home, cancelled):
    if home is None:
        import dirs
        path = Path(dirs.bookPath(bid))
    else:
        path = Path(home) / "database" / "book" / ("%03d" % (bid % 1000)) / ("%s.db" % bid)
    labels, fallback, titles, toc = {}, {}, {}, {}
    if path.is_file():
        with closing(_read_db(path)) as db:
            for pid, part, printed in db.execute("SELECT id,part,page FROM page ORDER BY id"):
                labels[pid] = (str(part or ""), printed or pid)
            cols = {row[1] for row in db.execute("PRAGMA table_info(page)")}
            if "body" in cols:
                sql = "SELECT id,body," + ("foot" if "foot" in cols else "''") + " FROM page"
                fallback.update((i,(b,f)) for i,b,f in db.execute(sql))
            toc = dict(db.execute("SELECT id,page FROM title ORDER BY page,id"))
    if bid >= 500000:
        store = path.parents[2] / "user" / "custom_books_ext.db"
        if store.is_file():
            with closing(_read_db(store)) as db:
                for pid,b,f,part,printed in db.execute(
                    "SELECT page_no,rendered_body,rendered_foot,part_label,printed_label FROM layer4_rendered_pages "
                    "JOIN layer1_sources USING(book_uid) WHERE shamela_book_id=?", (bid,)):
                    fallback[pid] = (b,f)
                    labels.setdefault(pid,(str(part or ""), printed or pid))
                for tid,t,target in db.execute("SELECT entry_order,title_text,page_no FROM book_toc_entries "
                                        "JOIN layer1_sources USING(book_uid) WHERE shamela_book_id=?", (bid,)):
                    titles[tid] = t
                    toc.setdefault(tid,target)
    try:
        for tid, title, _ in _documents(home, "title", bid, cancelled):
            titles[tid] = title
    except Exception:
        if not fallback and not labels:
            raise
    chapters, headings, current = {}, defaultdict(list), ""
    for tid,pid in sorted(toc.items(),key=lambda item:(item[1],item[0])):
        if titles.get(tid):
            headings[pid].append(titles[tid])
    for pid in sorted(labels):
        if headings[pid]:
            current = headings[pid][-1]
        chapters[pid] = current
    def row(pid, body, foot):
        part, num = labels.get(pid, ("",pid))
        return pid, part, num, chapters.get(pid,""), "\n".join(filter(None, headings[pid]+[body,foot]))
    seen = set()
    try:
        for pid,body,foot in _documents(home,"page",bid,cancelled):
            if pid in seen or (labels and pid not in labels):
                continue
            seen.add(pid)
            b,f = fallback.get(pid, ("",""))
            yield row(pid,body or b,foot or f)
    except Exception:
        if not labels or not (set(labels)-seen).issubset(fallback):
            raise
    for pid in sorted((set(labels)|set(fallback))-seen):
        if cancelled():
            return
        yield row(pid,*fallback.get(pid, ("","")))


def search_book_by_meaning(book_id, raw_query, cancel_fn=None, home=None):
    started = time.monotonic()
    cancelled = cancel_fn or (lambda: False)
    groups = _compile(raw_query)
    results, df, n, length = [], Counter(), 0, 0
    if groups:
        for pid,part,num,chapter,content in _pages(int(book_id),home,cancelled):
            if cancelled():
                break
            size = max(1,len(content.split()))
            n += 1
            length += size
            hit = _match(content,groups,cancelled)
            if not hit:
                continue
            tf, width, count, snippet = hit
            df.update(tf.keys())
            results.append(dict(page_id=pid,part=part,printed_page=num,chapter=chapter,
                evidence=count,snippet_html=snippet,match_summary="، ".join(tf),
                stats=(tf,width,size)))
    for result in results:
        tf,width,size = result.pop("stats")
        score = 0.0
        for word,freq in tf.items():
            idf = math.log(1 + (n-df[word]+.5)/(df[word]+.5))
            score += idf*freq*2.2/(freq+1.2*(.25+.75*size*n/length))
        result["score"] = score*(1+len(tf)/(width+2)+min(.5, result["evidence"]*4/size))
    results.sort(key=lambda r: (-r["score"],r["page_id"]))
    for rank,r in enumerate(results,1):
        r["rank"] = rank
        r["relevance_pct"] = max(1,round(100*r["score"]/results[0]["score"]))
    return dict(results=results,elapsed_ms=(time.monotonic()-started)*1000,
                total_candidates=n,concepts_summary=" • ".join(dict.fromkeys(
                    key for group in groups for sign,key,_,_ in group if sign != "-")))

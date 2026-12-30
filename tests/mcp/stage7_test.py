"""Stage 7 Verification: 17th Tool (search_semantic) Parity, Pagination, Policy, Cancellation, and Timeout."""
import importlib.util
import json
from pathlib import Path
import sys
import threading
import time
import types

D = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(D / 'ext_runtime' / 'src'))

from wire import Client
from shamela_mcp import schemas
from shamela_mcp.access_policy import Policy
from shamela_mcp.citations import CitationResolver
from shamela_mcp.engine import ShamelaReadOnlyEngine
from shamela_mcp.security import Fault
from shamela_mcp.semantic_adapter import search_semantic_book


def _load_native_semantic_engine():
    ext_pkg = types.ModuleType('shamela_ext')
    sys.modules['shamela_ext'] = ext_pkg
    th_spec = importlib.util.spec_from_file_location(
        'shamela_ext.semantic_thesaurus',
        D / 'app' / 'win' / '64' / '112' / 'lib' / 'shamela_ext' / 'semantic_thesaurus.py',
    )
    th_mod = importlib.util.module_from_spec(th_spec)
    sys.modules['shamela_ext.semantic_thesaurus'] = th_mod
    th_spec.loader.exec_module(th_mod)
    ext_pkg.semantic_thesaurus = th_mod

    se_spec = importlib.util.spec_from_file_location(
        'shamela_ext.semantic_engine',
        D / 'app' / 'win' / '64' / '112' / 'lib' / 'shamela_ext' / 'semantic_engine.py',
    )
    se_mod = importlib.util.module_from_spec(se_spec)
    sys.modules['shamela_ext.semantic_engine'] = se_mod
    se_spec.loader.exec_module(se_mod)
    return se_mod


def test_direct_parity_cancellation_and_timeout():
    se_mod = _load_native_semantic_engine()
    eng = ShamelaReadOnlyEngine(D)
    pol = Policy(public=True, personal=True)
    parity_cases = [
        (500004, 'الاستصحاب واليقين السابق والشك اللاحق'),
        (500004, 'حجية خبر الواحد'),
        (500001, 'الصلاة والطهارة'),
        (103249, '"الطهارة" أو "التيمم"'),
    ]
    parity_results = []
    try:
        with eng.snapshot() as r:
            books, ready, gen = eng.resolver.resolve(r, pol)
            refs = CitationResolver(eng, r, pol)

            for bid, q in parity_cases:
                gui_res = se_mod.search_book_by_meaning(bid, q, home=D)
                mcp_res = search_semantic_book(
                    eng, r, books, ready, pol, gen, refs,
                    {'book_id': bid, 'query': q, 'limit': 50},
                    threading.Event(),
                )
                gui_top = [(x['rank'], x['page_id'], x['relevance_pct'], x['evidence']) for x in gui_res['results'][:50]]
                mcp_top = [(x['rank'], x['page_id'], x['relevance_pct'], x['evidence_count']) for x in mcp_res['results'][:50]]
                assert gui_top == mcp_top
                assert gui_res['concepts_summary'] == mcp_res['concepts_summary']
                assert len(gui_res['results']) == mcp_res['coverage']['total_hits']
                for hit in mcp_res['results']:
                    assert '<b>' not in hit['excerpt'] and '</b>' not in hit['excerpt']
                parity_results.append({'book_id': bid, 'query': q, 'total_hits': len(gui_res['results']), 'parity_100_pct': True})

            # Cancellation test
            cancel_ev = threading.Event()
            cancel_ev.set()
            try:
                search_semantic_book(
                    eng, r, books, ready, pol, gen, refs,
                    {'book_id': 103249, 'query': 'بر الوالدين', 'limit': 10},
                    cancel_ev,
                )
                raise AssertionError('Expected CANCELLED')
            except Fault as err:
                assert str(err) == 'CANCELLED'

            # Timeout test (tiny 0.01s timeout on 4,464-page book -> partial_timeout coverage, no crash)
            to_res = search_semantic_book(
                eng, r, books, ready, pol, gen, refs,
                {'book_id': 103249, 'query': 'بر الوالدين', 'limit': 10},
                threading.Event(),
                timeout_sec=0.005,
            )
            assert to_res['coverage']['status'] == 'partial_timeout'
            assert to_res['coverage']['is_complete'] is False
            assert to_res['coverage']['total_hits_relation'] == 'lower_bound'
    finally:
        eng.close()
    return parity_results


def test_mcp_wire_17_tools_pagination_and_policy():
    assert len(schemas.TOOLS) == 17
    with Client() as c:
        tools = c.hello()
        assert len(tools) == 17
        sem_tool = next(t for t in tools if t['name'] == 'search_semantic')
        assert sem_tool['annotations']['readOnlyHint'] is True
        assert sem_tool['inputSchema']['additionalProperties'] is False

        # 1. Policy denial on personal book 500004 under default policy
        denied = c.call('search_semantic', {'book_id': 500004, 'query': 'الاستصحاب'})
        assert denied['result']['isError'] is True and 'POLICY_DENIED' in denied['result']['content'][0]['text']

        # 2. Readiness CATALOG_ONLY on uninstalled catalog book 108085
        uninst = c.call('search_semantic', {'book_id': 108085, 'query': 'الصلاة'})
        assert uninst['result']['isError'] is True and 'CATALOG_ONLY' in uninst['result']['content'][0]['text']

        # 3. Paginated search_semantic on book 103249 ("الطهارة" أو "التيمم" -> 32 hits across batches of 15)
        b1 = c.call('search_semantic', {'book_id': 103249, 'query': '"الطهارة" أو "التيمم"', 'limit': 15})['result']
        assert not b1['isError']
        assert json.loads(b1['content'][0]['text']) == b1['structuredContent']
        d1 = b1['structuredContent']['data']
        assert d1['coverage']['status'] == 'partial_has_more'
        assert d1['coverage']['returned_hits'] == 15
        cur1 = d1['coverage']['next_cursor']
        assert cur1

        b2 = c.call('search_semantic', {'book_id': 103249, 'query': '"الطهارة" أو "التيمم"', 'limit': 25, 'cursor': cur1})['result']
        assert not b2['isError']
        d2 = b2['structuredContent']['data']
        assert d2['coverage']['status'] == 'complete'
        all_pids = [x['page_id'] for x in d1['results']] + [x['page_id'] for x in d2['results']]
        assert len(all_pids) == len(set(all_pids)) == d1['coverage']['total_hits']
    return {'tools_registered': 17, 'paginated_semantic_hits': len(all_pids)}


if __name__ == '__main__':
    parity = test_direct_parity_cancellation_and_timeout()
    wire_res = test_mcp_wire_17_tools_pagination_and_policy()
    report = {
        'parity_cases': parity,
        'cancellation_verified': True,
        'timeout_partial_coverage_verified': True,
        'wire_17_tools': wire_res,
    }
    out = Path(__file__).with_name('stage7.json')
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), 'utf-8')
    print('STAGE 7 PASS:', json.dumps(report, ensure_ascii=False))

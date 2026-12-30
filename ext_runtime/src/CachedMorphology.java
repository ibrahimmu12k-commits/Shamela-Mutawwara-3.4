package shamela.download;

import java.io.IOException;
import java.io.Reader;
import org.apache.lucene.analysis.charfilter.HTMLStripCharFilter;
import ws.shamela.SplitWordCharFilter;
import java.util.*;
import org.apache.lucene.analysis.TokenFilter;
import org.apache.lucene.analysis.TokenStream;
import org.apache.lucene.analysis.tokenattributes.CharTermAttribute;
import org.apache.lucene.analysis.tokenattributes.PositionIncrementAttribute;
import ws.shamela.ArabicRootStemFilter;
import ws.shamela.MorphologyAnalyzer;
import ws.shamela.StemStore;

/** Memoize the original stem filter's ordered alternatives, never whole pages. */
public final class CachedMorphology extends MorphologyAnalyzer {
    private final BulkAnalyzer.Stage[] stages;

    public CachedMorphology(LinkedHashSet<HashMap<String,String>> maps, StemStore store) {
        super(new LinkedHashSet<>(), store, true);
        stages = maps.stream().map(BulkAnalyzer.Stage::new).toArray(BulkAnalyzer.Stage[]::new);
        // Obtain the original tokenizer and lowercase filter, then wrap the
        // same root filter below. Its input is a single normalized word.
        stem = false;
    }

    @Override protected Reader initReader(String field, Reader input) {
        // The 3.0 mapping removes tashkeel and tatweel, followed by the basic
        // map (which also removes tatweel). These fields do not store offsets.
        return BulkAnalyzer.normalize(new SplitWordCharFilter(new HTMLStripCharFilter(input)), stages);
    }

    @Override protected TokenStreamComponents createComponents(String field) {
        var original = super.createComponents(field);
        return new TokenStreamComponents(original.getSource(),
                new CachedRoots(original.getTokenStream(), stemStore));
    }

    private static final class Word extends TokenStream {
        private final CharTermAttribute term = addAttribute(CharTermAttribute.class);
        private String word;
        @Override public boolean incrementToken() {
            if (word == null) return false;
            clearAttributes();
            term.append(word);
            word = null;
            return true;
        }
    }

    private static final class CachedRoots extends TokenFilter {
        private final CharTermAttribute term = addAttribute(CharTermAttribute.class);
        private final PositionIncrementAttribute position = addAttribute(PositionIncrementAttribute.class);
        private final Word word = new Word();
        private final ArabicRootStemFilter filter;
        private final Map<String,String[]> cache = new LinkedHashMap<>(8192, 0.75f, true) {
            @Override protected boolean removeEldestEntry(Map.Entry<String,String[]> entry) {
                return size() > 32768;
            }
        };
        private String[] roots;
        private int next;

        CachedRoots(TokenStream input, StemStore store) {
            super(input);
            filter = new ArabicRootStemFilter(word, store);
        }

        private String[] lookup(String key) throws IOException {
            String[] known = cache.get(key);
            if (known != null) return known;
            word.word = key;
            filter.reset();
            var result = new ArrayList<String>(4);
            while (filter.incrementToken()) result.add(word.term.toString());
            filter.end();
            String[] found = result.toArray(String[]::new);
            if (key.length() <= 48) cache.put(key, found);
            return found;
        }

        @Override public void reset() throws IOException {
            super.reset();
            roots = null;
        }

        @Override public boolean incrementToken() throws IOException {
            if (roots == null || next == roots.length) {
                if (!input.incrementToken()) return false;
                roots = lookup(term.toString());
                next = 0;
                if (roots.length == 0) return true;
            } else {
                position.setPositionIncrement(0);
            }
            term.setEmpty().append(roots[next++]);
            return true;
        }

        @Override public void close() throws IOException {
            try { filter.close(); } finally { super.close(); }
        }
    }
}

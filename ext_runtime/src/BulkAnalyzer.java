package shamela.download;

import java.io.IOException;
import java.io.Reader;
import java.io.StringReader;
import java.io.UncheckedIOException;
import java.util.*;
import ws.shamela.CustomAnalyzer;

/**
 * For the worker's positions-only text fields. Stored fields still use the
 * original string. Do not use for highlighting or fields that store offsets.
 */
public final class BulkAnalyzer extends CustomAnalyzer {
    private final Stage[] stages;

    public BulkAnalyzer(String tokenizer, LinkedHashSet<HashMap<String,String>> maps,
                        LinkedHashSet<HashMap<String,String>> synonyms) {
        super(tokenizer, new LinkedHashSet<>(), synonyms);
        stages = maps.stream().map(Stage::new).toArray(Stage[]::new);
    }

    @Override protected Reader initReader(String field, Reader source) {
        // Preserve Shamela's HTML stripping and split-word handling before normalization.
        return normalize(super.initReader(field, source), stages);
    }

    static Reader normalize(Reader input, Stage[] stages) {
        try (Reader clean = input) {
            StringBuilder text = new StringBuilder();
            char[] buf = new char[2048];
            for (int n; (n = clean.read(buf)) != -1;) text.append(buf, 0, n);
            String value = text.toString();
            for (Stage stage : stages) value = stage.apply(value);
            return new StringReader(value);
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }

    private record Rule(String key, String value) {}

    // Same leftmost-longest, non-recursive replacement as MappingCharFilter.
    // Compile the existing maps once; do not duplicate Arabic spelling rules.
    static final class Stage {
        private final Rule[][] byFirst = new Rule[65536][];
        Stage(Map<String,String> map) {
            Map<Character,List<Rule>> grouped = new HashMap<>();
            map.forEach((k,v) -> grouped.computeIfAbsent(k.charAt(0), c -> new ArrayList<>())
                    .add(new Rule(k,v)));
            grouped.forEach((c,rules) -> {
                rules.sort(Comparator.comparingInt((Rule rule) -> rule.key.length()).reversed());
                byFirst[c] = rules.toArray(Rule[]::new);
            });
        }

        String apply(String text) {
            StringBuilder out = null;
            int start = 0;
            for (int i = 0; i < text.length(); i++) {
                Rule[] candidates = byFirst[text.charAt(i)];
                if (candidates == null) continue;
                for (Rule rule : candidates) {
                    if (!text.startsWith(rule.key, i)) continue;
                    if (out == null) out = new StringBuilder(text.length());
                    out.append(text, start, i).append(rule.value);
                    start = i + rule.key.length();
                    i = start - 1;
                    break;
                }
            }
            return out == null ? text : out.append(text, start, text.length()).toString();
        }
    }
}

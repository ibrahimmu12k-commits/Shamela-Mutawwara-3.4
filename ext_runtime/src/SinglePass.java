package shamela.download;

import java.io.IOException;
import java.util.ArrayList;
import org.apache.lucene.analysis.Analyzer;
import org.apache.lucene.analysis.TokenFilter;
import org.apache.lucene.analysis.TokenStream;
import org.apache.lucene.analysis.tokenattributes.PositionIncrementAttribute;
import org.apache.lucene.document.Document;
import org.apache.lucene.document.Field;
import org.apache.lucene.document.NumericDocValuesField;
import org.apache.lucene.index.IndexableField;
import org.apache.lucene.index.IndexWriter;
import org.apache.lucene.util.SmallFloat;

/** Only for Shamela 3.0's page and title schema and Lucene 10.6.1. */
public final class SinglePass {
    private SinglePass() {}

    // Lucene indexes fields in iteration order. Refuse to publish a bogus
    // length if a future writer reads the value before consuming the text.
    private static final class Length extends NumericDocValuesField {
        Length(String name) { super(name, 0L); }
        @Override public Number numericValue() {
            Number n = super.numericValue();
            if (n.longValue() < 0) throw new IllegalStateException("Unfinished " + name());
            return n;
        }
    }

    private static final class CountedText extends Field {
        private final Length length;
        CountedText(IndexableField field, Length length) {
            super(field.name(), field.stringValue(), field.fieldType());
            this.length = length;
            length.setLongValue(-1);
        }

        @Override public TokenStream tokenStream(Analyzer analyzer, TokenStream reuse) {
            return new TokenFilter(analyzer.tokenStream(name(), stringValue())) {
                private final PositionIncrementAttribute pos = addAttribute(PositionIncrementAttribute.class);
                private int count;
                @Override public boolean incrementToken() throws IOException {
                    if (!input.incrementToken()) return false;
                    // BookLengths.add counts non-overlapping tokens, not position gaps.
                    if (pos.getPositionIncrement() != 0) count++;
                    return true;
                }
                @Override public void end() throws IOException {
                    super.end();
                    length.setLongValue(Byte.toUnsignedInt(SmallFloat.intToByte4(count)));
                }
            };
        }
    }

    /** Keep the caller's reusable Document unchanged, including its stored text. */
    public static void write(IndexWriter writer, Document doc, boolean page) throws IOException {
        Length body = new Length("len_body");
        Length foot = page ? new Length("len_foot") : null;
        var fields = new ArrayList<IndexableField>(doc.getFields().size() + 2);
        for (IndexableField f : doc) {
            switch (f.name()) {
                case "body" -> fields.add(new CountedText(f, body));
                case "foot" -> fields.add(new CountedText(f, foot));
                case "len_body", "len_foot" -> { /* Recomputed below. */ }
                default -> fields.add(f);
            }
        }
        fields.add(body);
        if (page) fields.add(foot);
        writer.addDocument(fields);
    }
}

package org.apache.guacamole.remoteops;

import java.util.LinkedHashMap;
import java.util.Map;

/**
 * Small strict JSON codec for the fixed Gateway wire envelopes.
 *
 * <p>The public surface is deliberately limited to flat objects whose values
 * are returned as their textual JSON representation.  This is enough for the
 * fixed Gateway and FE012-04 POC envelopes without introducing a general JSON
 * object model into the extension.</p>
 */
public final class JsonCodec {

    private JsonCodec() {
    }

    public static String object(String... fields) {
        if (fields.length % 2 != 0)
            throw new IllegalArgumentException("JSON fields must be key/value pairs");
        StringBuilder result = new StringBuilder("{");
        for (int index = 0; index < fields.length; index += 2) {
            if (index > 0)
                result.append(',');
            result.append(quote(fields[index]));
            result.append(':');
            result.append(quote(fields[index + 1]));
        }
        return result.append('}').toString();
    }

    static String stringField(String json, String name) {
        String value = parseObject(json).get(name);
        if (value == null)
            throw new IllegalArgumentException("JSON field is missing: " + name);
        return value;
    }

    public static Map<String, String> parseObject(String json) {
        if (json == null)
            throw new IllegalArgumentException("JSON is null");
        Cursor cursor = new Cursor(json);
        cursor.skipWhitespace();
        cursor.expect('{');
        Map<String, String> values = new LinkedHashMap<String, String>();
        cursor.skipWhitespace();
        if (cursor.peek('}')) {
            cursor.advance();
            cursor.skipWhitespace();
            cursor.requireEnd();
            return values;
        }
        while (true) {
            String key = cursor.string();
            cursor.skipWhitespace();
            cursor.expect(':');
            cursor.skipWhitespace();
            String value = cursor.value();
            if (values.put(key, value) != null)
                throw new IllegalArgumentException("duplicate JSON field");
            cursor.skipWhitespace();
            if (cursor.peek('}')) {
                cursor.advance();
                cursor.skipWhitespace();
                cursor.requireEnd();
                return values;
            }
            cursor.expect(',');
            cursor.skipWhitespace();
        }
    }

    /** Quote one UTF-16 string as a JSON string value. */
    public static String quote(String value) {
        if (value == null)
            throw new IllegalArgumentException("JSON values must not be null");
        StringBuilder result = new StringBuilder("\"");
        for (int index = 0; index < value.length(); index++) {
            char character = value.charAt(index);
            switch (character) {
                case '"': result.append("\\\""); break;
                case '\\': result.append("\\\\"); break;
                case '\b': result.append("\\b"); break;
                case '\f': result.append("\\f"); break;
                case '\n': result.append("\\n"); break;
                case '\r': result.append("\\r"); break;
                case '\t': result.append("\\t"); break;
                default:
                    if (character < 0x20)
                        result.append(String.format("\\u%04x", (int) character));
                    else
                        result.append(character);
            }
        }
        return result.append('"').toString();
    }

    private static final class Cursor {
        private final String text;
        private int index;

        private Cursor(String text) {
            this.text = text;
        }

        private void skipWhitespace() {
            while (index < text.length() && Character.isWhitespace(text.charAt(index)))
                index++;
        }

        private boolean peek(char expected) {
            return index < text.length() && text.charAt(index) == expected;
        }

        private void expect(char expected) {
            if (!peek(expected))
                throw new IllegalArgumentException("invalid JSON envelope");
            index++;
        }

        private void advance() {
            index++;
        }

        private void requireEnd() {
            if (index != text.length())
                throw new IllegalArgumentException("trailing JSON content");
        }

        private String value() {
            if (peek('"'))
                return string();
            int start = index;
            while (index < text.length() && text.charAt(index) != ','
                    && text.charAt(index) != '}')
                index++;
            String scalar = text.substring(start, index).trim();
            if ("true".equals(scalar) || "false".equals(scalar)
                    || "null".equals(scalar)
                    || scalar.matches("-?(?:0|[1-9][0-9]*)(?:\\.[0-9]+)?(?:[eE][+-]?[0-9]+)?"))
                return scalar;
            throw new IllegalArgumentException("invalid JSON scalar");
        }

        private String string() {
            expect('"');
            StringBuilder result = new StringBuilder();
            while (index < text.length()) {
                char character = text.charAt(index++);
                if (character == '"')
                    return result.toString();
                if (character == '\\') {
                    if (index >= text.length())
                        throw new IllegalArgumentException("invalid JSON escape");
                    char escaped = text.charAt(index++);
                    switch (escaped) {
                        case '"': result.append('"'); break;
                        case '\\': result.append('\\'); break;
                        case '/': result.append('/'); break;
                        case 'b': result.append('\b'); break;
                        case 'f': result.append('\f'); break;
                        case 'n': result.append('\n'); break;
                        case 'r': result.append('\r'); break;
                        case 't': result.append('\t'); break;
                        case 'u': result.append(unicode()); break;
                        default: throw new IllegalArgumentException("invalid JSON escape");
                    }
                }
                else if (character < 0x20)
                    throw new IllegalArgumentException("control character in JSON string");
                else
                    result.append(character);
            }
            throw new IllegalArgumentException("unterminated JSON string");
        }

        private char unicode() {
            if (index + 4 > text.length())
                throw new IllegalArgumentException("invalid JSON unicode escape");
            int value = 0;
            for (int offset = 0; offset < 4; offset++) {
                int digit = Character.digit(text.charAt(index++), 16);
                if (digit < 0)
                    throw new IllegalArgumentException("invalid JSON unicode escape");
                value = value * 16 + digit;
            }
            return (char) value;
        }
    }
}

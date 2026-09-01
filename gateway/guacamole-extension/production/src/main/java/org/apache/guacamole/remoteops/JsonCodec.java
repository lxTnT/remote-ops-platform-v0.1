package org.apache.guacamole.remoteops;

import java.util.LinkedHashMap;
import java.util.Map;

/** Small strict JSON codec for the fixed Gateway wire envelopes. */
final class JsonCodec {

    private JsonCodec() {
    }

    static String object(String... fields) {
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

    static Map<String, String> parseObject(String json) {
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
            String value = cursor.string();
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

    /**
     * Parse the bounded scalar response envelope used by the formal transfer
     * contract.  Requests remain string-only; this response seam additionally
     * accepts JSON booleans and null for policy flags/path.  Nested values,
     * arrays, and arbitrary numbers are rejected.
     */
    static Map<String, String> parseScalarObject(String json) {
        return parseScalarObject(json, false);
    }

    /**
     * Parse a flat response which also carries bounded JSON integer fields.
     * The live transfer-status contract uses a numeric state fence; keep this
     * opt-in so the older redeem envelope remains string/boolean/null strict.
     */
    static Map<String, String> parseScalarObjectWithIntegers(String json) {
        return parseScalarObject(json, true);
    }

    private static Map<String, String> parseScalarObject(String json,
            boolean allowIntegers) {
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
            String value = cursor.scalar(allowIntegers);
            if (values.containsKey(key))
                throw new IllegalArgumentException("duplicate JSON field");
            values.put(key, value);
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

    private static String quote(String value) {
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

        private String scalar(boolean allowIntegers) {
            if (peek('"'))
                return string();
            int start = index;
            while (index < text.length() && text.charAt(index) != ','
                    && text.charAt(index) != '}')
                index++;
            String value = text.substring(start, index).trim();
            if ("true".equals(value) || "false".equals(value) || "null".equals(value))
                return "null".equals(value) ? null : value;
            if (allowIntegers && value.matches("-?(0|[1-9][0-9]*)"))
                return value;
            throw new IllegalArgumentException("invalid JSON scalar");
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

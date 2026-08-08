#!/usr/bin/env bash
set -euo pipefail

# Validate one controlled egress evidence file without printing its contents.
# The format is intentionally exact so stale placeholders, duplicate results,
# conflicting methods, or unreviewed extra status lines cannot self-authorize.

source_path="${1:-}"
label="${2:-controlled egress}"

fail() {
  echo "RESULT: FAIL"
  echo "REASON: ${label} evidence format is invalid"
  exit 1
}

[[ -n "$source_path" ]] || fail
if [[ "$source_path" == "-" ]]; then
  content="$(tr -d '\r')"
else
  [[ -r "$source_path" ]] || fail
  content="$(tr -d '\r' < "$source_path")"
fi

grep -Eiq '(PENDING|REPLACE)' <<<"$content" && fail

mapfile -t lines < <(printf '%s\n' "$content" | sed '/^[[:space:]]*$/d')
[[ "${#lines[@]}" -eq 3 ]] || fail

result_count=0
method_count=0
approval_count=0
for line in "${lines[@]}"; do
  case "$line" in
    "RESULT: PASS")
      result_count=$((result_count + 1))
      ;;
    "METHOD: IT_APPROVED_FIREWALL"|"METHOD: IT_APPROVED_PROXY"|"METHOD: IT_APPROVED_PROBE")
      method_count=$((method_count + 1))
      ;;
    "APPROVAL_REF: "*)
      approval_ref="${line#APPROVAL_REF: }"
      [[ "$approval_ref" =~ ^[A-Za-z0-9._:-]{1,128}$ ]] || fail
      approval_count=$((approval_count + 1))
      ;;
    *)
      fail
      ;;
  esac
done

[[ "$result_count" -eq 1 ]] || fail
[[ "$method_count" -eq 1 ]] || fail
[[ "$approval_count" -eq 1 ]] || fail

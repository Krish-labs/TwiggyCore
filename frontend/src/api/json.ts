// JSON numbers above Number.MAX_SAFE_INTEGER lose precision when parsed with
// the native JSON parser. Paise amounts are integer strings end-to-end on the
// browser side: before JSON.parse, numeric literals for monetary keys are
// converted to quoted integer strings by a string-aware scanner, so the exact
// formatter never receives a rounded Number.

const MONEY_KEY = "total_paise";
const MONEY_SUFFIX = "_paise";

function isMoneyKey(key: string): boolean {
  return key === MONEY_KEY || key.endsWith(MONEY_SUFFIX);
}

function isWhitespace(character: string): boolean {
  return character === " " || character === "\n" || character === "\r" || character === "\t";
}

function isNumberCharacter(character: string): boolean {
  return (character >= "0" && character <= "9") || character === "-" || character === "+" || character === "." || character === "e" || character === "E";
}

export function preserveExactPaiseNumbers(raw: string): string {
  let output = "";
  let index = 0;
  const length = raw.length;
  while (index < length) {
    const character = raw.charAt(index);
    if (character !== '"') {
      output += character;
      index += 1;
      continue;
    }
    const start = index;
    index += 1;
    while (index < length) {
      const current = raw.charAt(index);
      if (current === "\\") {
        index += 2;
        continue;
      }
      index += 1;
      if (current === '"') break;
    }
    const token = raw.slice(start, index);
    output += token;
    let key: unknown;
    try {
      key = JSON.parse(token);
    } catch {
      continue;
    }
    if (typeof key !== "string" || !isMoneyKey(key)) continue;
    let cursor = index;
    while (cursor < length && isWhitespace(raw.charAt(cursor))) cursor += 1;
    if (raw.charAt(cursor) !== ":") continue;
    cursor += 1;
    while (cursor < length && isWhitespace(raw.charAt(cursor))) cursor += 1;
    const numberStart = cursor;
    if (raw.charAt(cursor) === "-" || (raw.charAt(cursor) >= "0" && raw.charAt(cursor) <= "9")) {
      while (cursor < length && isNumberCharacter(raw.charAt(cursor))) cursor += 1;
      const literal = raw.slice(numberStart, cursor);
      if (/^-?\d+$/.test(literal)) {
        output += raw.slice(index, numberStart) + `"${literal}"`;
        index = cursor;
      }
    }
  }
  return output;
}

export function parseJsonExact<T>(raw: string): T {
  return JSON.parse(preserveExactPaiseNumbers(raw)) as T;
}

const arabicMarks = /[\u0640\u064B-\u065F\u0670]/g;

function tokenKey(token: string): string {
  return token
    .normalize("NFD")
    .replace(/\p{M}+/gu, "")
    .replace(arabicMarks, "")
    .toLocaleLowerCase()
    .replace(/[أإآٱ]/g, "ا")
    .replace(/ى/g, "ي")
    .replace(/ة/g, "ه")
    .replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, "");
}

function tokens(text: string): { value: string; start: number; end: number }[] {
  const result: { value: string; start: number; end: number }[] = [];
  const pattern = /\S+/gu;
  for (const match of text.matchAll(pattern)) {
    const start = match.index ?? 0;
    result.push({ value: match[0], start, end: start + match[0].length });
  }
  return result;
}

/**
 * Append a chunk transcript while removing words repeated from the audio overlap.
 * Existing text is never rewritten; only the new suffix is returned in `addition`.
 */
export function mergeTranscript(
  existing: string,
  incoming: string,
  overlap: boolean,
): { text: string; addition: string } {
  const clean = incoming.trim();
  if (!clean) return { text: existing, addition: "" };
  let remaining = clean;
  if (existing.trim() && overlap) {
    const previous = tokens(existing);
    const next = tokens(clean);
    const previousKeys = previous.map((token) => tokenKey(token.value));
    const nextKeys = next.map((token) => tokenKey(token.value));
    const limit = Math.min(12, previous.length, next.length);
    for (let size = limit; size > 0; size -= 1) {
      const left = previousKeys.slice(previousKeys.length - size).join(" ");
      const right = nextKeys.slice(0, size).join(" ");
      if (left === right) {
        remaining = clean.slice(next[size - 1].end).trimStart();
        break;
      }
    }
  }
  if (!remaining) return { text: existing, addition: "" };
  const text = existing ? `${existing}${/\s$/.test(existing) ? "" : " "}${remaining}` : remaining;
  return { text, addition: remaining };
}

/** Append finalized dictation without changing existing draft text or exceeding the field limit. */
export function appendDictation(existing: string, addition: string, maxLength = 1000): string {
  const clean = addition.trim().replace(/\s+/g, " ");
  if (!clean) return existing;
  const separator = !existing || /\s$/.test(existing) ? "" : " ";
  const available = maxLength - existing.length - separator.length;
  if (available <= 0) return existing;
  return existing + separator + clean.slice(0, available).trimEnd();
}

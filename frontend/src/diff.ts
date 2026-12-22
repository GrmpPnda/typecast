/**
 * Word-level text diff.
 *
 * Myers' O(ND) algorithm in its linear-space form (find the middle snake,
 * split, recurse), after trimming the common prefix and suffix. The previous
 * version filled an LCS table of (old words x new words) cells, which for a
 * 60,000-word scene compared with its last revision is 3.6 billion cells: it
 * would stall or crash the tab. This one uses memory proportional to the
 * length of the texts and time proportional to length x number of changes.
 *
 * A deadline bounds pathological inputs (two unrelated texts): past it, the
 * remaining span is reported as one deletion plus one insertion, which is
 * still a correct diff, just a coarse one.
 */

export interface DiffRange {
  from: number;
  to: number;
}

export type DiffOp = "equal" | "insert" | "delete";

export interface DiffSegment {
  op: DiffOp;
  text: string;
}

interface Token {
  text: string;
  from: number;
  to: number;
}

const EQUAL = 0;
const INSERT = 1;
const DELETE = -1;
type Op = [number, number, number]; // [kind, start, end) in the old (delete/equal) or new (insert) token list

/**
 * Words, punctuation, and the whitespace between them, so the text can be
 * rebuilt exactly. Punctuation is its own token, so "gulls." against "gulls,"
 * shows one changed mark rather than a changed word. Apostrophes and hyphens
 * inside a word stay part of it.
 */
function tokenizeWithSpace(text: string): Token[] {
  const tokens: Token[] = [];
  const re = /\s+|[\p{L}\p{N}\p{M}]+(?:['\u2019-][\p{L}\p{N}\p{M}]+)*|[^\s]/gu;
  let m: RegExpExecArray | null;
  while ((m = re.exec(text)) !== null) {
    tokens.push({ text: m[0], from: m.index, to: m.index + m[0].length });
  }
  return tokens;
}

/** Words only (whitespace ignored), for highlighting changed words in place. */
function tokenizeWords(text: string): Token[] {
  const tokens: Token[] = [];
  const re = /\S+/g;
  let m: RegExpExecArray | null;
  while ((m = re.exec(text)) !== null) {
    tokens.push({ text: m[0], from: m.index, to: m.index + m[0].length });
  }
  return tokens;
}

/** Map each distinct token to a small integer so comparisons are cheap. */
function intern(a: Token[], b: Token[]): [Int32Array, Int32Array] {
  const ids = new Map<string, number>();
  const encode = (tokens: Token[]) => {
    const out = new Int32Array(tokens.length);
    tokens.forEach((t, i) => {
      let id = ids.get(t.text);
      if (id === undefined) {
        id = ids.size;
        ids.set(t.text, id);
      }
      out[i] = id;
    });
    return out;
  };
  return [encode(a), encode(b)];
}

class Differ {
  ops: Op[] = [];
  constructor(
    private a: Int32Array,
    private b: Int32Array,
    private deadline: number
  ) {}

  /** Diff a[aLo, aHi) against b[bLo, bHi), appending ops in order. */
  run(aLo: number, aHi: number, bLo: number, bHi: number): void {
    const { a, b } = this;
    // Common prefix.
    let pre = 0;
    while (aLo + pre < aHi && bLo + pre < bHi && a[aLo + pre] === b[bLo + pre]) pre++;
    if (pre) this.push(EQUAL, aLo, aLo + pre);
    aLo += pre;
    bLo += pre;
    // Common suffix.
    let suf = 0;
    while (aHi - suf > aLo && bHi - suf > bLo && a[aHi - suf - 1] === b[bHi - suf - 1]) suf++;
    const sufStart = aHi - suf;
    aHi -= suf;
    bHi -= suf;

    if (aLo === aHi) {
      if (bLo < bHi) this.push(INSERT, bLo, bHi);
    } else if (bLo === bHi) {
      this.push(DELETE, aLo, aHi);
    } else if (Date.now() > this.deadline) {
      this.push(DELETE, aLo, aHi);
      this.push(INSERT, bLo, bHi);
    } else {
      const split = this.bisect(aLo, aHi, bLo, bHi);
      if (split === null) {
        this.push(DELETE, aLo, aHi);
        this.push(INSERT, bLo, bHi);
      } else {
        const [x, y] = split;
        this.run(aLo, x, bLo, y);
        this.run(x, aHi, y, bHi);
      }
    }
    if (suf) this.push(EQUAL, sufStart, sufStart + suf);
  }

  /**
   * Find where a shortest edit path crosses the middle, searching forward from
   * the start and backward from the end at once (Myers 1986, section 4b).
   * Returns the split point in absolute indices, or null past the deadline.
   */
  private bisect(aLo: number, aHi: number, bLo: number, bHi: number): [number, number] | null {
    const { a, b } = this;
    const n = aHi - aLo;
    const m = bHi - bLo;
    const maxD = Math.ceil((n + m) / 2);
    const offset = maxD;
    const size = 2 * maxD + 2;
    const v1 = new Int32Array(size).fill(-1);
    const v2 = new Int32Array(size).fill(-1);
    v1[offset + 1] = 0;
    v2[offset + 1] = 0;
    const delta = n - m;
    // If the difference in lengths is odd, the forward path meets the reverse
    // path while extending forward; otherwise while extending in reverse.
    const front = delta % 2 !== 0;
    let k1start = 0, k1end = 0, k2start = 0, k2end = 0;
    for (let d = 0; d < maxD; d++) {
      if ((d & 63) === 0 && Date.now() > this.deadline) return null;
      for (let k1 = -d + k1start; k1 <= d - k1end; k1 += 2) {
        const i1 = offset + k1;
        let x1 = k1 === -d || (k1 !== d && v1[i1 - 1] < v1[i1 + 1]) ? v1[i1 + 1] : v1[i1 - 1] + 1;
        let y1 = x1 - k1;
        while (x1 < n && y1 < m && a[aLo + x1] === b[bLo + y1]) {
          x1++;
          y1++;
        }
        v1[i1] = x1;
        if (x1 > n) k1end += 2;
        else if (y1 > m) k1start += 2;
        else if (front) {
          const i2 = offset + delta - k1;
          if (i2 >= 0 && i2 < size && v2[i2] !== -1 && x1 >= n - v2[i2]) {
            return [aLo + x1, bLo + y1];
          }
        }
      }
      for (let k2 = -d + k2start; k2 <= d - k2end; k2 += 2) {
        const i2 = offset + k2;
        let x2 = k2 === -d || (k2 !== d && v2[i2 - 1] < v2[i2 + 1]) ? v2[i2 + 1] : v2[i2 - 1] + 1;
        let y2 = x2 - k2;
        while (x2 < n && y2 < m && a[aHi - x2 - 1] === b[bHi - y2 - 1]) {
          x2++;
          y2++;
        }
        v2[i2] = x2;
        if (x2 > n) k2end += 2;
        else if (y2 > m) k2start += 2;
        else if (!front) {
          const i1 = offset + delta - k2;
          if (i1 >= 0 && i1 < size && v1[i1] !== -1) {
            const x1 = v1[i1];
            const y1 = offset + x1 - i1;
            if (x1 >= n - x2) return [aLo + x1, bLo + y1];
          }
        }
      }
    }
    return null;
  }

  private push(kind: number, start: number, end: number): void {
    const last = this.ops[this.ops.length - 1];
    if (last && last[0] === kind && last[2] === start) last[2] = end;
    else this.ops.push([kind, start, end]);
  }
}

function diffTokenLists(a: Token[], b: Token[], timeoutMs: number): Op[] {
  const [ia, ib] = intern(a, b);
  const differ = new Differ(ia, ib, Date.now() + timeoutMs);
  differ.run(0, ia.length, 0, ib.length);
  return differ.ops;
}

/**
 * Diff two texts word by word. Concatenating the "equal" and "delete"
 * segments gives `original`; "equal" and "insert" give `current`.
 */
export function diffText(original: string, current: string, timeoutMs = 2000): DiffSegment[] {
  const a = tokenizeWithSpace(original);
  const b = tokenizeWithSpace(current);
  const ops = diffTokenLists(a, b, timeoutMs);
  const segments: DiffSegment[] = [];
  for (const [kind, start, end] of ops) {
    const source = kind === INSERT ? b : a;
    const text = source.slice(start, end).map((t) => t.text).join("");
    const op: DiffOp = kind === EQUAL ? "equal" : kind === INSERT ? "insert" : "delete";
    const last = segments[segments.length - 1];
    if (last && last.op === op) last.text += text;
    else segments.push({ op, text });
  }
  return segments;
}

/** Words added and removed, for a summary line. */
export function diffStats(segments: DiffSegment[]): { added: number; removed: number } {
  const words = (s: string) => (s.match(/\S+/g) || []).length;
  let added = 0;
  let removed = 0;
  for (const seg of segments) {
    if (seg.op === "insert") added += words(seg.text);
    else if (seg.op === "delete") removed += words(seg.text);
  }
  return { added, removed };
}

/**
 * Character ranges in `current` holding words that are not in `original`.
 * Used to highlight AI edits in place. Whitespace changes are ignored.
 */
export function diffRanges(original: string, current: string): DiffRange[] {
  if (!original || !current) return [];
  const oldTokens = tokenizeWords(original);
  const newTokens = tokenizeWords(current);
  const ranges: DiffRange[] = [];
  for (const [kind, start, end] of diffTokenLists(oldTokens, newTokens, 1000)) {
    if (kind !== INSERT || end <= start) continue;
    ranges.push({ from: newTokens[start].from, to: newTokens[end - 1].to });
  }
  return ranges;
}

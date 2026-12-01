// Finds a campus place by the words someone used for it ("the canteen",
// "CSE data science block", "Admission Office"), for links and plans that name
// a place instead of carrying its id.

const STOP = new Set(['the', 'a', 'an', 'of', 'and', 'to', 'at', 'in', 'on', 'for', 'biet', 'b.i.e.t', 'college', 'bapuji', 'institute',
  'engineering', 'technology', 'davanagere', 'davangere', 'entrance', 'block', 'building', 'department', 'dept', 'office', 'room', 'hall']);

const words = (s: string) => s.toLowerCase().replace(/[^a-z0-9\s]/g, ' ').split(/\s+/).filter((w) => w.length > 1 && !STOP.has(w));
const stem = (w: string) => w.replace(/(ies|es|s)$/, '');

export interface Named { id: string; name: string; code?: string | null }

/** The best place for a name, or null when nothing shares a meaningful word with it. */
export function matchPlace<T extends Named>(places: T[], query: string): T | null {
  const q = new Set(words(query).map(stem));
  if (!q.size) return null;
  let best: T | null = null, bestScore = 0;
  for (const p of places) {
    const name = words(`${p.name} ${p.code ?? ''}`).map(stem);
    if (!name.length) continue;
    const hits = name.filter((w) => q.has(w)).length;
    if (!hits) continue;
    // Most of the query found, in the shortest name.
    const score = hits / q.size + hits / name.length / 2;
    if (score > bestScore) { bestScore = score; best = p; }
  }
  return best;
}

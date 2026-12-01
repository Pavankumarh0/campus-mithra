// Plans and answers from the kiosk travel inside the link: /plan#<data>, where
// data is raw-deflated JSON in base64url (server/planner.py share_link).
// Nothing is stored on a server; the phone keeps its own ticks.

export interface PlanStep { do: string; where: string; bring: string }
export interface SharedPlan {
  kind: 'plan' | 'answer';
  title: string;
  summary: string;
  steps: PlanStep[];
  rules: string[];
  contact: string;
  answer: string;
  sources: string[];
}

const str = (v: unknown, max = 500) => (typeof v === 'string' ? v.slice(0, max) : '');
const list = (v: unknown) => (Array.isArray(v) ? v : []);

export async function decodePlan(hash: string): Promise<SharedPlan | null> {
  const data = hash.replace(/^#/, '').trim();
  if (!data || !/^[A-Za-z0-9_-]+$/.test(data) || data.length > 2000) return null;
  try {
    const b64 = data.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - (data.length % 4)) % 4);
    const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
    const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('deflate-raw'));
    const o = JSON.parse(await new Response(stream).text()) as Record<string, unknown>;
    if (o.v !== 1 || (o.k !== 'p' && o.k !== 'a')) return null;
    return {
      kind: o.k === 'p' ? 'plan' : 'answer',
      title: str(o.t, 160) || 'Your campus plan',
      summary: str(o.s),
      steps: list(o.st).slice(0, 12).map((s) => ({ do: str(list(s)[0], 200), where: str(list(s)[1], 100), bring: str(list(s)[2], 200) })).filter((s) => s.do),
      rules: list(o.r).map((x) => str(x, 200)).filter(Boolean).slice(0, 6),
      contact: str(o.c, 200),
      answer: str(o.a, 2000),
      sources: list(o.src).map((x) => str(x, 80)).filter(Boolean),
    };
  } catch {
    return null;
  }
}

/** Consecutive steps at the same place, as one stop on the walk. */
export function stops(steps: PlanStep[]): { where: string; steps: { index: number; step: PlanStep }[] }[] {
  const out: { where: string; steps: { index: number; step: PlanStep }[] }[] = [];
  steps.forEach((step, index) => {
    const last = out[out.length - 1];
    if (last && step.where && last.where.toLowerCase() === step.where.toLowerCase()) last.steps.push({ index, step });
    else out.push({ where: step.where, steps: [{ index, step }] });
  });
  return out;
}

/** Everything to carry, once each, in the order it is first needed. */
export function toBring(steps: PlanStep[]): string[] {
  const seen = new Map<string, string>();
  for (const s of steps)
    for (const item of s.bring.split(/,|;|\band\b/).map((x) => x.trim()).filter(Boolean))
      if (!seen.has(item.toLowerCase())) seen.set(item.toLowerCase(), item);
  return [...seen.values()];
}

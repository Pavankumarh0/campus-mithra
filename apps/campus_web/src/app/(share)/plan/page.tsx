'use client';

import Link from 'next/link';
import { useEffect, useState } from 'react';
import { CheckCircle2, Circle, MapPin, Package, ShieldCheck, Phone } from 'lucide-react';
import { EmptyState, PageHeader, Skeleton, cx } from '@/components/ui';
import { decodePlan, stops, toBring, type SharedPlan } from '@/lib/plan-link';
import { NavigateLink, PlanMap, usePlanPlaces } from '@/components/PlanMap';

// Opened from the kiosk's QR code: /plan#<data>. The plan is inside the link;
// ticks are kept on this phone only.

export default function PlanPage() {
  const [plan, setPlan] = useState<SharedPlan | null | undefined>(undefined);
  const [key, setKey] = useState('');
  const [done, setDone] = useState<number[]>([]);

  useEffect(() => {
    const read = () => {
      // /plan?s=<id>: a long plan the kiosk saved on the site (short QR code);
      // /plan#<data>: the plan inside the link itself.
      const saved = new URLSearchParams(window.location.search).get('s');
      if (saved) {
        setKey(`plan-done:s:${saved}`);
        void fetch(`/api/share/${encodeURIComponent(saved)}`)
          .then((r) => (r.ok ? r.json() : null))
          .then((r: { data?: string } | null) => (r?.data ? decodePlan(r.data) : null))
          .catch(() => null)
          .then(setPlan);
        return;
      }
      const hash = window.location.hash;
      setKey(`plan-done:${hash.slice(1, 61)}`);
      void decodePlan(hash).then(setPlan);
    };
    read();
    window.addEventListener('hashchange', read);
    return () => window.removeEventListener('hashchange', read);
  }, []);
  useEffect(() => {
    if (!key) return;
    try { setDone(JSON.parse(localStorage.getItem(key) ?? '[]')); } catch { setDone([]); }
  }, [key]);

  function toggle(i: number) {
    const next = done.includes(i) ? done.filter((x) => x !== i) : [...done, i];
    setDone(next);
    try { localStorage.setItem(key, JSON.stringify(next)); } catch { /* private mode: ticks last this visit */ }
  }

  if (plan === undefined) return <Skeleton className="mx-auto h-96 max-w-2xl" />;
  if (!plan) {
    return <div className="mx-auto max-w-2xl"><EmptyState title="This link is incomplete"
      body="Scan the QR code on the Campus Mithra kiosk again, or ask the kiosk for a new plan." /></div>;
  }

  if (plan.kind === 'answer') return <Answer plan={plan} />;

  return <Journey plan={plan} done={done} toggle={toggle} />;
}

function Answer({ plan }: { plan: SharedPlan }) {
  // Only questions about a place get its map ("where is the canteen", "how do I reach the library").
  const asksWay = /\b(where|way|directions?|route|reach|locat\w*|maps?|navigate|go to|get to|find)\b/i.test(plan.title);
  const { places } = usePlanPlaces(asksWay ? [plan.title] : []);
  const place = places[0] ?? null;
    return (
      <div className="mx-auto max-w-2xl space-y-4">
        <PageHeader eyebrow="From the campus kiosk" title={plan.title} />
        <div className="card p-5 text-lg leading-relaxed">{plan.answer}</div>
        {place && (
          <>
            <PlanMap places={[place]} />
            <div className="flex items-center justify-between gap-3 rounded-2xl bg-white p-4">
              <p className="font-semibold">{place.name}</p>
              <NavigateLink place={place} name={place.name} />
            </div>
          </>
        )}
        {plan.sources.length > 0 && <p className="text-sm text-slate-600">From: {plan.sources.join(', ')}</p>}
        <Footer />
      </div>
    );
}

function Journey({ plan, done, toggle }: { plan: SharedPlan; done: number[]; toggle: (i: number) => void }) {
  const groups = stops(plan.steps);
  const { places, find } = usePlanPlaces(groups.map((g) => g.where));
  const bring = toBring(plan.steps);
  const finished = done.length >= plan.steps.length;
  return (
    <div className="mx-auto max-w-2xl space-y-5">
      <PageHeader eyebrow="Your campus journey" title={plan.title} subtitle={plan.summary} />
      <p className="text-sm font-semibold">{done.length} of {plan.steps.length} done · {groups.length} stop{groups.length === 1 ? '' : 's'}</p>

      <PlanMap places={places} />

      {bring.length > 0 && (
        <section className="card p-5">
          <h2 className="label-caps flex items-center gap-2"><Package className="h-4 w-4" aria-hidden /> Carry with you</h2>
          <ul className="mt-2 list-disc space-y-1 pl-5">{bring.map((b) => <li key={b}>{b}</li>)}</ul>
        </section>
      )}

      <ol className="space-y-4">
        {groups.map((g, n) => (
          <li key={n} className="card p-5">
            <div className="flex items-center gap-3">
              <span className="grid h-9 w-9 shrink-0 place-items-center rounded-full border-2 border-ink bg-sun font-extrabold">{n + 1}</span>
              <h2 className="flex flex-1 items-center gap-1.5 text-lg font-bold"><MapPin className="h-4 w-4" aria-hidden />{g.where || 'Next'}</h2>
              {g.where && <NavigateLink place={find(g.where)} name={g.where} />}
            </div>
            <ul className="mt-3 space-y-3">
              {g.steps.map(({ index, step }) => {
                const ok = done.includes(index);
                return (
                  <li key={index}>
                    <button type="button" onClick={() => toggle(index)} aria-pressed={ok}
                      className="flex w-full items-start gap-3 rounded-xl p-2 text-left hover:bg-ink/5">
                      {ok ? <CheckCircle2 className="mt-0.5 h-5 w-5 shrink-0 text-emerald-700" aria-hidden /> : <Circle className="mt-0.5 h-5 w-5 shrink-0" aria-hidden />}
                      <span>
                        <span className={cx('block font-medium', ok && 'text-slate-500 line-through')}>{step.do}</span>
                        {step.bring && <span className="block text-sm text-slate-600">Bring: {step.bring}</span>}
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
          </li>
        ))}
      </ol>
      {finished && <p className="rounded-2xl bg-mint p-4 font-semibold">All done. Have a good visit!</p>}

      {plan.rules.length > 0 && (
        <section className="card p-5">
          <h2 className="label-caps flex items-center gap-2"><ShieldCheck className="h-4 w-4" aria-hidden /> College rules to keep in mind</h2>
          <ul className="mt-2 list-disc space-y-1 pl-5">{plan.rules.map((r) => <li key={r}>{r}</li>)}</ul>
        </section>
      )}
      {plan.contact && <p className="flex items-center gap-2 text-sm"><Phone className="h-4 w-4" aria-hidden /> Help: {plan.contact}</p>}
      <Footer />
    </div>
  );
}

function Footer() {
  return (
    <div className="space-y-3 text-sm text-slate-600">
      <Link href="/map" className="inline-flex items-center gap-1.5 font-semibold text-ink underline"><MapPin className="h-4 w-4" aria-hidden /> Find these places on the campus map</Link>
      <p>Prepared by the Campus Mithra kiosk from BIET&apos;s published information. Confirm fees and dates with the office before paying.</p>
    </div>
  );
}

'use client';

import { useEffect, useState } from 'react';
import { MessageSquareWarning, ShieldCheck } from 'lucide-react';
import { useAuth, apiFetch } from '@/components/AuthProvider';
import { RequireMember } from '@/components/RequireMember';
import { Badge, Button, EmptyState, ErrorBox, Field, ListSkeleton, Notice, PageHeader } from '@/components/ui';
import { timeAgo } from '@/lib/format';

// Students share what the college gets wrong (or right): placements, labs,
// hostel, management... Everyone sees the words, never the name; only
// administrators can see who wrote each one. The campus kiosk quotes these as
// "students have reported", next to the college's official information.

type Item = { id: string; category: string; text: string; createdAt: string };
type Listing = { feedback: Item[]; categories: Record<string, string> };

export default function FeedbackPage() {
  return <RequireMember why="Sign in with your college account to read and share student feedback.">{() => <Feedback />}</RequireMember>;
}

function Feedback() {
  const { idToken, profile } = useAuth();
  const [data, setData] = useState<Listing | null>(null);
  const [error, setError] = useState('');
  const [category, setCategory] = useState('');
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState(false);
  const [filter, setFilter] = useState('');
  const canWrite = profile?.role !== 'staff';

  async function load() {
    try { setData(await apiFetch<Listing>(idToken, '/api/feedback')); setError(''); }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }
  useEffect(() => { void load(); }, []);   // eslint-disable-line react-hooks/exhaustive-deps

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true); setError(''); setSent(false);
    try {
      await apiFetch(idToken, '/api/feedback', { method: 'POST', body: JSON.stringify({ category, text }) });
      setText(''); setCategory(''); setSent(true);
      await load();
    } catch (err) { setError(err instanceof Error ? err.message : String(err)); }
    finally { setBusy(false); }
  }

  const cats = data?.categories ?? {};
  const shown = (data?.feedback ?? []).filter((f) => !filter || f.category === filter);
  return (
    <div className="mx-auto max-w-3xl space-y-6">
      <PageHeader eyebrow="Student voice" title="Report an issue or share feedback"
        subtitle="Placements, labs, hostel, management, anything about the college. Your name is never shown to other students or visitors." />

      {canWrite && (
        <form onSubmit={(e) => void submit(e)} className="card space-y-4 p-5">
          <Notice tone="blue">
            <span className="flex items-start gap-2"><ShieldCheck className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
              Others see only what you write. College administrators can see who wrote it, so false or abusive reviews can be removed.
              The campus kiosk may tell parents and students what students have reported, always marked as student feedback.</span>
          </Notice>
          <Field label="What is it about?" htmlFor="fb-cat" required>
            <select id="fb-cat" className="input" value={category} onChange={(e) => setCategory(e.target.value)} required>
              <option value="">Choose...</option>
              {Object.entries(cats).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </Field>
          <Field label="Your feedback" htmlFor="fb-text" required hint={`${text.trim().length}/2000 · be specific and factual: what happened, where, when.`}>
            <textarea id="fb-text" className="input min-h-32" value={text} onChange={(e) => setText(e.target.value)} minLength={20} maxLength={2000} required />
          </Field>
          <div className="flex items-center gap-3">
            <Button type="submit" busy={busy} disabled={!category || text.trim().length < 20}>Share feedback</Button>
            {sent && <span className="text-sm font-semibold text-emerald-700">Thank you, it is shared.</span>}
          </div>
        </form>
      )}

      {error && <ErrorBox message={error} onRetry={() => void load()} />}

      <section className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-xl font-extrabold">What students have reported</h2>
          <select aria-label="Filter by topic" className="input w-auto" value={filter} onChange={(e) => setFilter(e.target.value)}>
            <option value="">All topics</option>
            {Object.entries(cats).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </div>
        {!data && !error ? <ListSkeleton count={3} />
          : shown.length === 0 ? <EmptyState icon={<MessageSquareWarning className="h-6 w-6" />} title="No feedback yet" body="Be the first to share how things really are." />
          : shown.map((f) => (
            <article key={f.id} className="card p-4">
              <div className="mb-2 flex items-center gap-2 text-sm">
                <Badge tone="slate">{cats[f.category] ?? f.category}</Badge>
                <span className="text-slate-500">A student · {timeAgo(new Date(f.createdAt))}</span>
              </div>
              <p className="whitespace-pre-line text-slate-800">{f.text}</p>
            </article>
          ))}
      </section>
    </div>
  );
}

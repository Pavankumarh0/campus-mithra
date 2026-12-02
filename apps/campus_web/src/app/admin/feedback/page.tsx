'use client';

import { useEffect, useState } from 'react';
import { Eye, EyeOff, MessageSquareWarning, Trash2 } from 'lucide-react';
import { useAuth, apiFetch } from '@/components/AuthProvider';
import { Badge, Button, EmptyState, ErrorBox, ListSkeleton, PageHeader, Tabs } from '@/components/ui';
import { timeAgo } from '@/lib/format';

// Student feedback with who wrote it (administrators only). Hide what looks
// false or misleading - it leaves the student page and the kiosk's answers -
// or delete it for good.

type Item = {
  id: string; category: string; text: string; createdAt: string; status: 'published' | 'hidden';
  author: { uid: string; displayName: string; username: string; department: string | null; role: string } | null;
};

const CATS: Record<string, string> = {
  placements: 'Placements', academics: 'Teaching & academics', facilities: 'Facilities & labs', hostel: 'Hostel',
  canteen: 'Canteen & food', transport: 'Transport', management: 'Management & administration', fees: 'Fees', safety: 'Safety', other: 'Other',
};

export default function AdminFeedback() {
  const { idToken } = useAuth();
  const [items, setItems] = useState<Item[] | null>(null);
  const [error, setError] = useState('');
  const [tab, setTab] = useState<'published' | 'hidden'>('published');
  const [busy, setBusy] = useState('');

  async function load() {
    try { setItems((await apiFetch<{ feedback: Item[] }>(idToken, '/api/admin/feedback')).feedback); setError(''); }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }
  useEffect(() => { void load(); }, []);   // eslint-disable-line react-hooks/exhaustive-deps

  async function act(f: Item, action: 'hide' | 'show' | 'delete') {
    if (action === 'delete' && !window.confirm('Delete this feedback for good? This cannot be undone.')) return;
    setBusy(f.id + action); setError('');
    try {
      await apiFetch(idToken, `/api/admin/feedback/${f.id}`, action === 'delete'
        ? { method: 'DELETE' }
        : { method: 'PATCH', body: JSON.stringify({ status: action === 'hide' ? 'hidden' : 'published' }) });
      await load();
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(''); }
  }

  const shown = (items ?? []).filter((f) => f.status === tab);
  return (
    <div>
      <PageHeader title="Student feedback"
        subtitle="What students reported about the college. Only administrators see who wrote each one. Hidden feedback leaves the student page and the kiosk's answers." />
      <Tabs value={tab} onChange={setTab} tabs={[
        { value: 'published', label: `Published (${(items ?? []).filter((f) => f.status === 'published').length})` },
        { value: 'hidden', label: `Hidden (${(items ?? []).filter((f) => f.status === 'hidden').length})` },
      ]} />
      {error && <ErrorBox message={error} onRetry={() => void load()} />}
      {!items && !error ? <ListSkeleton count={3} />
        : shown.length === 0 ? <EmptyState icon={<MessageSquareWarning className="h-6 w-6" />} title="Nothing here" body={tab === 'published' ? 'Students have not shared feedback yet.' : 'No hidden feedback.'} />
        : <div className="space-y-3">{shown.map((f) => (
          <article key={f.id} className="card p-5">
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <Badge tone="slate">{CATS[f.category] ?? f.category}</Badge>
              <span className="text-slate-500">{timeAgo(new Date(f.createdAt))}</span>
            </div>
            <p className="mt-3 whitespace-pre-line text-slate-800">{f.text}</p>
            <p className="mt-3 rounded-lg bg-amber-50 p-2 text-sm text-amber-900">
              <strong>Written by:</strong>{' '}
              {f.author ? <>{f.author.displayName || 'No name'} (@{f.author.username || f.author.uid}){f.author.department ? ` · ${f.author.department}` : ''} · {f.author.role}</> : 'unknown'}
            </p>
            <div className="mt-3 flex flex-wrap gap-2">
              {f.status === 'published'
                ? <Button variant="secondary" size="sm" busy={busy === f.id + 'hide'} onClick={() => void act(f, 'hide')}><EyeOff className="h-4 w-4" /> Hide</Button>
                : <Button variant="secondary" size="sm" busy={busy === f.id + 'show'} onClick={() => void act(f, 'show')}><Eye className="h-4 w-4" /> Publish again</Button>}
              <Button variant="danger" size="sm" busy={busy === f.id + 'delete'} onClick={() => void act(f, 'delete')}><Trash2 className="h-4 w-4" /> Delete</Button>
            </div>
          </article>
        ))}</div>}
    </div>
  );
}

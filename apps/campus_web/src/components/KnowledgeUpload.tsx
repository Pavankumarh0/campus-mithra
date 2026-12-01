'use client';

import { useState } from 'react';
import { FileUp, Trash2 } from 'lucide-react';
import { Badge, Button, ErrorBox, Field, Modal, Notice, cx } from '@/components/ui';
import { importCampusKnowledge } from '@/lib/admin-data';
import type { CampusKnowledge } from '@/lib/data';
import { friendlyError } from '@/lib/errors';
import { KNOWLEDGE_ACCEPT, MAX_ENTRIES, readKnowledgeFile, type KnowledgeDraft } from '@/lib/knowledge-import';

/** Upload several files at once, look over what will be added, then save. */
export function KnowledgeUpload({ open, uid, existing, onClose, onDone }: {
  open: boolean; uid: string; existing: CampusKnowledge[]; onClose: () => void; onDone: (message: string) => void;
}) {
  const [drafts, setDrafts] = useState<KnowledgeDraft[]>([]);
  const [problems, setProblems] = useState<string[]>([]);
  const [reading, setReading] = useState(false);
  const [saved, setSaved] = useState<number | null>(null);
  const [over, setOver] = useState(false);
  const [sourceType, setSourceType] = useState<CampusKnowledge['sourceType']>('handbook');
  const [status, setStatus] = useState<'draft' | 'published'>('published');
  const [replace, setReplace] = useState(true);
  const busy = saved !== null;

  const byTitle = new Map(existing.map((e) => [e.title.trim().toLowerCase(), e]));
  const updates = replace ? drafts.filter((d) => byTitle.has(d.title.trim().toLowerCase())).length : 0;
  const files = [...new Set(drafts.map((d) => d.file))];

  function close() {
    if (busy) return;
    setDrafts([]); setProblems([]);
    onClose();
  }

  async function add(list: FileList | null) {
    if (!list?.length) return;
    setReading(true);
    const found: KnowledgeDraft[] = [], bad: string[] = [];
    for (const file of Array.from(list)) {
      try { found.push(...await readKnowledgeFile(file)); } catch (e) { bad.push(e instanceof Error ? e.message : String(e)); }
    }
    const names = new Set(found.map((d) => d.file));
    setDrafts((old) => [...old.filter((d) => !names.has(d.file)), ...found]);   // choosing a file again replaces it
    setProblems(bad);
    setReading(false);
  }

  async function save() {
    setProblems([]); setSaved(0);
    try {
      const n = await importCampusKnowledge(drafts, { sourceType, status, access: 'public' }, uid, replace ? existing : [], setSaved);
      setDrafts([]);
      onDone(`${n.created} added and ${n.updated} updated from ${files.length} file(s).${status === 'published' ? ' The kiosk can answer from them within about a minute.' : ' They are drafts: publish them when checked.'}`);
    } catch (e) { setProblems([friendlyError(e)]); } finally { setSaved(null); }
  }

  return (
    <Modal open={open} onClose={close} title="Upload knowledge files" wide>
      <div className="space-y-4">
        {problems.map((p) => <ErrorBox key={p} message={p} />)}
        <label htmlFor="kb-files" onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)}
          onDrop={(e) => { e.preventDefault(); setOver(false); void add(e.dataTransfer.files); }}
          className={cx('flex cursor-pointer flex-col items-center gap-2 rounded-2xl border-2 border-dashed border-ink p-6 text-center focus-within:ring-4', over ? 'bg-mint' : 'bg-white/70')}>
          <FileUp className="h-6 w-6" aria-hidden />
          <span className="font-semibold">{reading ? 'Reading files...' : 'Drop files here, or choose files'}</span>
          <span className="text-xs text-slate-600">Markdown, TXT, CSV or PDF, up to 15 MB each. Markdown is split at each ## heading; a CSV with Question and Answer columns makes one entry per question.</span>
          <input id="kb-files" type="file" multiple accept={KNOWLEDGE_ACCEPT} disabled={reading || busy} className="sr-only"
            onChange={(e) => { void add(e.target.files); e.target.value = ''; }} />
        </label>
        <Notice tone="amber">Check the text before publishing: the kiosk repeats it to visitors. Do not upload private student or staff records.</Notice>

        {drafts.length > 0 && <>
          <p className="text-sm"><strong>{drafts.length}</strong> entries from {files.length} file(s): {drafts.length - updates} new, {updates} replacing an entry with the same title.</p>
          {drafts.length > MAX_ENTRIES && <ErrorBox message={`Upload at most ${MAX_ENTRIES} entries at a time. Remove some.`} />}
          <ul className="max-h-64 divide-y divide-slate-100 overflow-y-auto rounded-2xl border-2 border-ink/15 bg-white">
            {drafts.map((d, i) => (
              <li key={`${d.file}-${i}`} className="flex items-start gap-3 px-4 py-2">
                <div className="min-w-0 flex-1">
                  <p className="truncate text-sm font-medium">{d.title}</p>
                  <p className="line-clamp-2 text-xs text-slate-600">{d.body}</p>
                  <p className="text-xs text-slate-500">{d.file} · {d.body.length.toLocaleString()} characters</p>
                </div>
                {replace && byTitle.has(d.title.trim().toLowerCase()) && <Badge tone="amber">replaces</Badge>}
                <Button size="sm" variant="ghost" disabled={busy} aria-label={`Remove ${d.title}`} onClick={() => setDrafts(drafts.filter((_, j) => j !== i))}><Trash2 className="h-4 w-4" /></Button>
              </li>
            ))}
          </ul>
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Source type" htmlFor="kb-type"><select id="kb-type" className="input" value={sourceType} onChange={(e) => setSourceType(e.target.value as CampusKnowledge['sourceType'])}>
              <option value="handbook">Handbook text</option><option value="faq">FAQ</option><option value="policy">Policy</option><option value="procedure">Procedure</option><option value="general">General</option>
            </select></Field>
            <Field label="Save as" htmlFor="kb-status"><select id="kb-status" className="input" value={status} onChange={(e) => setStatus(e.target.value as 'draft' | 'published')}>
              <option value="published">Published (kiosk answers from it)</option><option value="draft">Draft (check first)</option>
            </select></Field>
          </div>
          <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={replace} onChange={(e) => setReplace(e.target.checked)} /> Replace entries that have the same title</label>
        </>}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="secondary" disabled={busy} onClick={close}>Cancel</Button>
          <Button type="button" busy={busy} disabled={!drafts.length || drafts.length > MAX_ENTRIES || reading} onClick={save}>
            {busy ? `Saving ${saved} of ${drafts.length}` : `Save ${drafts.length || ''} entries`}
          </Button>
        </div>
      </div>
    </Modal>
  );
}

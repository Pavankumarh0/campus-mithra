// Turns files an admin uploads (Dashboard > Campus knowledge) into entries the
// kiosk can search. Runs in the browser; the original file is never stored.

export interface KnowledgeDraft { title: string; body: string; file: string }

export const KNOWLEDGE_ACCEPT = '.md,.markdown,.txt,.csv,.pdf';
export const MAX_FILE_BYTES = 15 * 1024 * 1024;
export const MAX_BODY = 18_000;      // the security rules allow 20,000
export const MAX_ENTRIES = 600;      // one upload

const tidy = (s: string) => s.replace(/\r\n?/g, '\n').replace(/[ \t]+\n/g, '\n').replace(/\n{3,}/g, '\n\n').trim();
const baseName = (file: string) => file.replace(/\.[^.]+$/, '').replace(/[_-]+/g, ' ').replace(/^\d+\s+/, '').trim();

/** Splits at paragraph, then line, then sentence breaks, never over `max`. */
export function splitLong(text: string, max = MAX_BODY): string[] {
  const out: string[] = [];
  let rest = text.trim();
  while (rest.length > max) {
    const head = rest.slice(0, max);
    const at = [head.lastIndexOf('\n\n'), head.lastIndexOf('\n'), head.lastIndexOf('. ') + 1, head.lastIndexOf(' ')].find((i) => i > max / 2) ?? max;
    out.push(rest.slice(0, at).trim());
    rest = rest.slice(at).trim();
  }
  if (rest) out.push(rest);
  return out;
}

function entry(file: string, title: string, body: string): KnowledgeDraft[] {
  const parts = splitLong(tidy(body));
  return parts.map((b, i) => ({ file, title: (parts.length > 1 ? `${title.slice(0, 145)} (${i + 1})` : title).slice(0, 160), body: b }));
}

/** Markdown: one entry per "## heading", so each can be found on its own. */
export function fromMarkdown(file: string, text: string): KnowledgeDraft[] {
  const t = tidy(text);
  const doc = /^#\s+(.+)$/m.exec(t)?.[1].trim() || baseName(file);
  const sections = t.split(/^##\s+/m);
  const intro = sections[0].replace(/^#\s+.+$/m, '').trim();
  return [
    ...(intro ? entry(file, doc, intro) : []),
    ...sections.slice(1).flatMap((s) => {
      const nl = s.indexOf('\n');
      const heading = (nl < 0 ? s : s.slice(0, nl)).trim();
      const body = nl < 0 ? '' : s.slice(nl + 1).trim();
      return body ? entry(file, `${doc} - ${heading}`, body) : [];
    }),
  ];
}

/** RFC 4180 rows: quoted cells may hold commas, quotes and line breaks. */
export function csvRows(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [], cell = '', quoted = false;
  const t = text.replace(/^﻿/, '');
  for (let i = 0; i < t.length; i++) {
    const c = t[i];
    if (quoted) {
      if (c === '"' && t[i + 1] === '"') { cell += '"'; i++; } else if (c === '"') quoted = false; else cell += c;
    } else if (c === '"') quoted = true;
    else if (c === ',') { row.push(cell); cell = ''; }
    else if (c === '\n' || c === '\r') {
      if (c === '\r' && t[i + 1] === '\n') i++;
      row.push(cell); rows.push(row); row = []; cell = '';
    } else cell += c;
  }
  if (cell || row.length) { row.push(cell); rows.push(row); }
  return rows.map((r) => r.map((x) => x.trim())).filter((r) => r.some(Boolean));
}

/** CSV: each row becomes a sentence that repeats the column names. */
export function fromCsv(file: string, text: string): KnowledgeDraft[] {
  const [head, ...rows] = csvRows(text);
  if (!head) return [];
  // Question,Answer sheets: one entry per question.
  const q = head.findIndex((h) => /^question$/i.test(h)), a = head.findIndex((h) => /^answer$/i.test(h));
  if (q >= 0 && a >= 0) return rows.flatMap((r) => (r[q] && r[a] ? entry(file, r[q], r[a]) : []));
  const lines = rows.map((r) => r.map((v, i) => (v ? `${head[i] || `column ${i + 1}`}: ${v}` : '')).filter(Boolean).join('; ') + '.');
  return entry(file, baseName(file), lines.join('\n'));
}

async function pdfText(file: File): Promise<string> {
  const pdfjs = await import('pdfjs-dist');
  pdfjs.GlobalWorkerOptions.workerSrc = new URL('pdfjs-dist/build/pdf.worker.min.mjs', import.meta.url).toString();
  const task = pdfjs.getDocument({ data: await file.arrayBuffer() });
  const doc = await task.promise;
  try {
    const pages: string[] = [];
    for (let n = 1; n <= doc.numPages; n++) {
      const content = await (await doc.getPage(n)).getTextContent();
      pages.push(content.items.map((it) => ('str' in it ? it.str + (it.hasEOL ? '\n' : '') : '')).join(''));
    }
    return pages.join('\n\n');
  } finally {
    await task.destroy();
  }
}

/** Reads one uploaded file. Throws an Error with a message for the admin. */
export async function readKnowledgeFile(file: File): Promise<KnowledgeDraft[]> {
  if (file.size > MAX_FILE_BYTES) throw new Error(`${file.name}: larger than 15 MB.`);
  const ext = file.name.toLowerCase().split('.').pop();
  let drafts: KnowledgeDraft[];
  if (ext === 'pdf') {
    let text = '';
    try { text = tidy(await pdfText(file)); } catch { throw new Error(`${file.name}: this PDF could not be read (it may be damaged or password protected).`); }
    if (text.length < 40) throw new Error(`${file.name}: no text found. Scanned PDFs need OCR first.`);
    drafts = entry(file.name, baseName(file.name), text);
  } else if (ext === 'md' || ext === 'markdown') drafts = fromMarkdown(file.name, await file.text());
  else if (ext === 'csv') drafts = fromCsv(file.name, await file.text());
  else if (ext === 'txt') drafts = entry(file.name, baseName(file.name), await file.text());
  else throw new Error(`${file.name}: use .md, .txt, .csv or .pdf.`);
  if (!drafts.length) throw new Error(`${file.name}: nothing to import.`);
  return drafts;
}

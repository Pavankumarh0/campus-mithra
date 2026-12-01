// Turns files an admin uploads (Dashboard > Campus knowledge) into entries the
// kiosk can search. Runs in the browser; the original file is never stored.

export interface KnowledgeDraft { title: string; body: string; file: string }

export const KNOWLEDGE_ACCEPT = '.md,.markdown,.txt,.csv,.pdf,.docx,.png,.jpg,.jpeg,.webp,.bmp';
export type OcrLanguage = 'eng' | 'eng+kan' | 'eng+hin';
const IMAGE = /^(png|jpe?g|webp|bmp)$/;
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

/** The group an entry belongs to: one uploaded file ("Fees - KCET" -> "Fees", "Brochure (3)" -> "Brochure"). */
export function fileGroup(title: string): string {
  return title.split(' - ')[0].replace(/\s*\(\d+\)$/, '').trim();
}

// --- Word (.docx): a zip; the text is word/document.xml -------------------------

async function inflate(bytes: Uint8Array, method: number): Promise<Uint8Array> {
  if (method === 0) return bytes;
  if (method !== 8) throw new Error('unsupported compression');
  const stream = new Blob([bytes as Uint8Array<ArrayBuffer>]).stream().pipeThrough(new DecompressionStream('deflate-raw'));
  return new Uint8Array(await new Response(stream).arrayBuffer());
}

/** One file out of a zip archive, or null. */
export async function unzipEntry(buf: ArrayBuffer, name: string): Promise<Uint8Array | null> {
  const v = new DataView(buf);
  let end = -1;
  for (let i = buf.byteLength - 22; i >= Math.max(0, buf.byteLength - 65_557); i--) if (v.getUint32(i, true) === 0x06054b50) { end = i; break; }
  if (end < 0) throw new Error('not a zip file');
  let p = v.getUint32(end + 16, true);
  const count = v.getUint16(end + 10, true);
  const dec = new TextDecoder();
  for (let i = 0; i < count && v.getUint32(p, true) === 0x02014b50; i++) {
    const method = v.getUint16(p + 10, true), size = v.getUint32(p + 20, true);
    const nameLen = v.getUint16(p + 28, true), extra = v.getUint16(p + 30, true), comment = v.getUint16(p + 32, true);
    const local = v.getUint32(p + 42, true);
    if (dec.decode(new Uint8Array(buf, p + 46, nameLen)) === name) {
      const start = local + 30 + v.getUint16(local + 26, true) + v.getUint16(local + 28, true);
      return inflate(new Uint8Array(buf, start, size), method);
    }
    p += 46 + nameLen + extra + comment;
  }
  return null;
}

const xmlText = (s: string) => s.replace(/<[^>]+>/g, '').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&apos;/g, "'").replace(/&amp;/g, '&');

/** Word XML -> Markdown: headings become ##, table rows "a | b | c". */
export function docxToMarkdown(xml: string): string {
  const body = xml.replace(/<w:tab\/>/g, ' ').replace(/<w:br[^>]*\/>/g, '\n');
  const out: string[] = [];
  const para = (p: string) => xmlText((p.match(/<w:t(?:\s[^>]*)?>[^<]*<\/w:t>/g) ?? []).join('')).trim();
  for (const block of body.match(/<w:tbl>[\s\S]*?<\/w:tbl>|<w:p[ >][\s\S]*?<\/w:p>/g) ?? []) {
    if (block.startsWith('<w:tbl>')) {
      for (const row of block.match(/<w:tr[ >][\s\S]*?<\/w:tr>/g) ?? []) {
        const cells = (row.match(/<w:tc>[\s\S]*?<\/w:tc>/g) ?? []).map((c) => (c.match(/<w:p[ >][\s\S]*?<\/w:p>/g) ?? []).map(para).join(' '));
        if (cells.some(Boolean)) out.push(cells.join(' | '));
      }
      out.push('');
      continue;
    }
    const text = para(block);
    if (!text) continue;
    const level = /<w:pStyle w:val="(?:Heading|heading|Title)(\d?)"/.exec(block);
    out.push(level ? `\n${Number(level[1] || 1) <= 2 ? '##' : '###'} ${text}\n` : text);
  }
  return out.join('\n');
}

// --- text in images and scanned PDFs (tesseract.js, in the browser) -------------

async function ocr(images: (Blob | HTMLCanvasElement)[], lang: OcrLanguage, onStatus?: (s: string) => void): Promise<string> {
  const { createWorker } = await import('tesseract.js');
  onStatus?.('Loading the text reader (first time: up to a minute)...');
  const worker = await createWorker(lang);
  try {
    const pages: string[] = [];
    for (let i = 0; i < images.length; i++) {
      onStatus?.(`Reading text: page ${i + 1} of ${images.length}...`);
      pages.push((await worker.recognize(images[i])).data.text);
    }
    return pages.join('\n\n');
  } finally {
    await worker.terminate();
  }
}

async function pdfPagesAsImages(file: File, maxPages = 30): Promise<HTMLCanvasElement[]> {
  const pdfjs = await import('pdfjs-dist');
  pdfjs.GlobalWorkerOptions.workerSrc = new URL('pdfjs-dist/build/pdf.worker.min.mjs', import.meta.url).toString();
  const task = pdfjs.getDocument({ data: await file.arrayBuffer() });
  const doc = await task.promise;
  try {
    const out: HTMLCanvasElement[] = [];
    for (let n = 1; n <= Math.min(doc.numPages, maxPages); n++) {
      const page = await doc.getPage(n);
      const viewport = page.getViewport({ scale: 2 });
      const canvas = document.createElement('canvas');
      canvas.width = viewport.width; canvas.height = viewport.height;
      await page.render({ canvas, canvasContext: canvas.getContext('2d')!, viewport }).promise;
      out.push(canvas);
    }
    return out;
  } finally {
    await task.destroy();
  }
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
export async function readKnowledgeFile(file: File, opts: { lang?: OcrLanguage; onStatus?: (s: string) => void } = {}): Promise<KnowledgeDraft[]> {
  if (file.size > MAX_FILE_BYTES) throw new Error(`${file.name}: larger than 15 MB.`);
  const ext = file.name.toLowerCase().split('.').pop() ?? '';
  const lang = opts.lang ?? 'eng';
  let drafts: KnowledgeDraft[];
  if (ext === 'pdf') {
    let text = '';
    try { text = tidy(await pdfText(file)); } catch { throw new Error(`${file.name}: this PDF could not be read (it may be damaged or password protected).`); }
    if (text.length < 40) {          // scanned: read the text out of the page images
      text = tidy(await ocr(await pdfPagesAsImages(file), lang, opts.onStatus));
      if (text.length < 20) throw new Error(`${file.name}: no readable text, even in the page images.`);
    }
    drafts = entry(file.name, baseName(file.name), text);
  } else if (IMAGE.test(ext)) {
    const text = tidy(await ocr([file], lang, opts.onStatus));
    if (text.length < 10) throw new Error(`${file.name}: no readable text in this image.`);
    drafts = entry(file.name, baseName(file.name), text);
  } else if (ext === 'docx') {
    const xml = await unzipEntry(await file.arrayBuffer(), 'word/document.xml').catch(() => null);
    if (!xml) throw new Error(`${file.name}: this Word file could not be read. Save it as .docx again, or as PDF.`);
    const md = docxToMarkdown(new TextDecoder().decode(xml));
    drafts = /^##\s/m.test(md) ? fromMarkdown(file.name, `# ${baseName(file.name)}\n${md}`) : entry(file.name, baseName(file.name), md);
  } else if (ext === 'md' || ext === 'markdown') drafts = fromMarkdown(file.name, await file.text());
  else if (ext === 'csv') drafts = fromCsv(file.name, await file.text());
  else if (ext === 'txt') drafts = entry(file.name, baseName(file.name), await file.text());
  else throw new Error(`${file.name}: use PDF, Word (.docx), an image, Markdown, TXT or CSV. Old .doc files: save as .docx first.`);
  if (!drafts.length) throw new Error(`${file.name}: nothing to import.`);
  return drafts;
}

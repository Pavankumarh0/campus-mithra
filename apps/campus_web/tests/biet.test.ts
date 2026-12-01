import { describe, expect, it } from 'vitest';
import biet from '@/data/biet-campus.json';
import { csvRows, docxToMarkdown, fileGroup, fromCsv, fromMarkdown, MAX_BODY, readKnowledgeFile, splitLong, unzipEntry } from '@/lib/knowledge-import';
import { checkMap, findRoute, type CampusMap } from '@/lib/navigation';

describe('BIET campus map', () => {
  const map = biet.map as CampusMap;
  it('has no faults', () => {
    const p = checkMap(map, biet.buildings);
    expect(p).toEqual({ broken: [], unreachable: [], missingEntrance: [], cutOff: [], stacked: [] });
  });
  it('has no buildings, and every path point is reachable', () => {
    expect(biet.buildings).toEqual([]);
    expect(biet.removedBuildingIds).toHaveLength(11);
    expect(map.nodes.filter((n) => n.buildingId)).toEqual([]);
    for (const n of map.nodes.slice(1)) expect(findRoute(map, map.nodes[0].id, n.id), n.id).not.toBeNull();
  });
});

describe('knowledge upload', () => {
  it('splits markdown at headings', () => {
    const d = fromMarkdown('03_fees.md', '# Fees\nIntro.\n\n## KCET\nRs. 1\n\n## Empty\n\n## COMEDK\r\nRs. 2');
    expect(d.map((x) => [x.title, x.body])).toEqual([['Fees', 'Intro.'], ['Fees - KCET', 'Rs. 1'], ['Fees - COMEDK', 'Rs. 2']]);
  });
  it('reads quoted CSV and question sheets', () => {
    expect(csvRows('a,b\n"x, ""y""\nz",2\n')).toEqual([['a', 'b'], ['x, "y"\nz', '2']]);
    expect(fromCsv('faq.csv', 'Question,Answer\nWhere?,Here')).toEqual([{ file: 'faq.csv', title: 'Where?', body: 'Here' }]);
    expect(fromCsv('fees.csv', 'Branch,Fee\nCSE,10')[0].body).toBe('Branch: CSE; Fee: 10.');
  });
  it('keeps every entry under the rules limit and loses nothing', () => {
    const text = 'word '.repeat(12_000);
    const parts = splitLong(text);
    expect(parts.every((p) => p.length <= MAX_BODY)).toBe(true);
    expect(parts.join(' ').split(/\s+/).length).toBe(12_000);
  });
  it('refuses other files', async () => {
    await expect(readKnowledgeFile(new File(['x'], 'a.exe'))).rejects.toThrow('use PDF');
  });
});

describe('Word files and file groups', () => {
  const DOCX = 'UEsDBBQAAAAIAI2zgV0rhCYSBgAAAAQAAAATAAAAW0NvbnRlbnRfVHlwZXNdLnhtbLOp0LcDAFBLAwQUAAAACACNs4FdGB/z0fMAAACIAgAAEQAAAHdvcmQvZG9jdW1lbnQueG1slVLBSsNAEP2VYQ8eu+hFjEmgpWA9BAoe9DrZHa1kkw27k679e5ONjagpwcs8mHnzHsObNCTaqq6mhuGjNo1PQiaCyNOQlFafBmxj2bsIT3wyBCE5osnEjlC/N2/XQuapnDixcL6znsmA6wz5YcqR40bmpPtFfkAmUMZ68oAMd7Av4Arr9h4et33H9cMDqYr0alaKSxNhVFO/1TfGqmpmUZ7Jf1ee0WlqLu/Iye2C57p2HR/wf65bt4KXRVM5HbwYzc1sNAX55Ug2jrB6Rc8/mOcxljLi8DSJb1FRJlpHntyRRA63wLZPcV3MHzO+lvz+vfwTUEsBAhQAFAAAAAgAjbOBXSuEJhIGAAAABAAAABMAAAAAAAAAAAAAAIABAAAAAFtDb250ZW50X1R5cGVzXS54bWxQSwECFAAUAAAACACNs4FdGB/z0fMAAACIAgAAEQAAAAAAAAAAAAAAgAE3AAAAd29yZC9kb2N1bWVudC54bWxQSwUGAAAAAAIAAgCAAAAAWQEAAAAA';
  it('reads headings, text and tables out of a .docx', async () => {
    const buf = Uint8Array.from(atob(DOCX), (c) => c.charCodeAt(0)).buffer;
    const xml = new TextDecoder().decode((await unzipEntry(buf, 'word/document.xml'))!);
    const md = docxToMarkdown(xml);
    expect(md).toContain('## Hostel rules');
    expect(md).toContain('Gate closes at 9 PM & IDs are checked.');
    expect(md).toContain('Amrutha | Dr. X');
    expect(md).toContain('Breakfast 7 to 9 AM');
    const d = fromMarkdown('rules.docx', '# Hostel handbook' + String.fromCharCode(10) + md);
    expect(d.map((x) => x.title)).toEqual(['Hostel handbook - Hostel rules', 'Hostel handbook - Mess']);
    expect(await unzipEntry(buf, 'missing.xml')).toBeNull();
  });
  it('groups entries by the file they came from', () => {
    expect(fileGroup('Fees - KCET fees')).toBe('Fees');
    expect(fileGroup('Brochure (3)')).toBe('Brochure');
    expect(fileGroup('Library rules')).toBe('Library rules');
  });
});

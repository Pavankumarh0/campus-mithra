import { describe, expect, it } from 'vitest';
import biet from '@/data/biet-campus.json';
import { csvRows, fromCsv, fromMarkdown, MAX_BODY, readKnowledgeFile, splitLong } from '@/lib/knowledge-import';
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
    await expect(readKnowledgeFile(new File(['x'], 'a.exe'))).rejects.toThrow('.pdf');
  });
});

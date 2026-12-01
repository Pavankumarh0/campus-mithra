// The dashboard's "Load BIET Davanagere" and knowledge upload, against the rules.
import { readFileSync } from 'node:fs';
import { afterAll, beforeAll, beforeEach, describe, it } from 'vitest';
import { assertFails, assertSucceeds, initializeTestEnvironment } from '@firebase/rules-unit-testing';
import { collection, doc, serverTimestamp, setDoc, writeBatch } from 'firebase/firestore';

const biet = JSON.parse(readFileSync(new URL('../../apps/campus_web/src/data/biet-campus.json', import.meta.url), 'utf8'));
let env;
beforeAll(async () => {
  env = await initializeTestEnvironment({
    projectId: 'demo-campus-mithra-biet',
    firestore: { rules: readFileSync(new URL('../firestore.rules', import.meta.url), 'utf8') },
  });
});
afterAll(async () => { await env?.cleanup(); });
beforeEach(async () => {
  await env.clearFirestore();
  await env.withSecurityRulesDisabled(async (ctx) => {
    const db = ctx.firestore();
    for (const [uid, role] of [['admin1', 'admin'], ['stu1', 'student']]) await setDoc(doc(db, `users/${uid}`), { username: uid, displayName: uid, role, status: 'active' });
    await setDoc(doc(db, 'buildings/old'), { name: 'Old block', code: 'OLD', category: 'academic', x: 1, y: 1, w: 1, h: 1, published: true, isSample: true });
    await setDoc(doc(db, 'locations/old-room'), { name: 'Old room', type: 'lab', keywords: [], published: true, isSample: true });
  });
});
const as = (uid, role) => env.authenticatedContext(uid, { role, active: true }).firestore();

function load(db) {
  const b = writeBatch(db);
  b.set(doc(db, 'campusMap/main'), { ...biet.map, updatedAt: serverTimestamp() });
  for (const { id, ...rest } of biet.buildings) b.set(doc(db, `buildings/${id}`), { ...rest, updatedAt: serverTimestamp() });
  for (const id of biet.removedBuildingIds) b.delete(doc(db, `buildings/${id}`));
  for (const p of ['buildings/old', 'locations/old-room']) b.update(doc(db, p), { published: false, updatedAt: serverTimestamp() });
  return b.commit();
}
function upload(db, uid, n) {
  const b = writeBatch(db);
  for (let i = 0; i < n; i++) b.set(doc(collection(db, 'campusKnowledge')), {
    title: `Entry ${i}`, body: 'x'.repeat(18_000), sourceType: 'handbook', status: 'published', access: 'public',
    updatedAt: serverTimestamp(), publishedAt: serverTimestamp(), createdBy: uid, isSample: false, createdAt: serverTimestamp(),
  });
  return b.commit();
}
describe('BIET dashboard features', () => {
  it('lets only an admin load the campus', async () => {
    await assertFails(load(as('stu1', 'student')));
    await assertSucceeds(load(as('admin1', 'admin')));
  });
  it('lets only an admin upload a full batch of knowledge', async () => {
    await assertFails(upload(as('stu1', 'student'), 'stu1', 2));
    await assertSucceeds(upload(as('admin1', 'admin'), 'admin1', 200));
  });
});

import 'server-only';
import { Timestamp, type DocumentData } from 'firebase-admin/firestore';
import { adminServices } from './admin';

// Student feedback about the college (placements, facilities, management...).
//
//   feedback/{id}         what was said - no name in it. Students, the kiosk's
//                         AI and the public pages only ever see this.
//   feedbackAuthors/{id}  who said it - read only by administrators, so a fake
//                         or misleading review can be traced and removed.
//
// Both are written only here, with the Admin SDK (the security rules allow no
// client access to either), so a name can never leak into the public record.

export const FEEDBACK_CATEGORIES = {
  placements: 'Placements',
  academics: 'Teaching & academics',
  facilities: 'Facilities & labs',
  hostel: 'Hostel',
  canteen: 'Canteen & food',
  transport: 'Transport',
  management: 'Management & administration',
  fees: 'Fees',
  safety: 'Safety',
  other: 'Other',
} as const;
export type FeedbackCategory = keyof typeof FEEDBACK_CATEGORIES;
export type FeedbackStatus = 'published' | 'hidden';

export interface PublicFeedback { id: string; category: FeedbackCategory; text: string; createdAt: string }
export interface AdminFeedback extends PublicFeedback {
  status: FeedbackStatus;
  author: { uid: string; displayName: string; username: string; department: string | null; role: string } | null;
}

const iso = (t: unknown) => (t instanceof Timestamp ? t.toDate().toISOString() : new Date(0).toISOString());

function toPublic(id: string, d: DocumentData): PublicFeedback {
  return { id, category: d.category, text: d.text, createdAt: iso(d.createdAt) };
}

/** Newest first. */
export async function listPublished(limit = 100): Promise<PublicFeedback[]> {
  // Sorted here rather than in the query, so no composite index has to be deployed.
  const snap = await adminServices().db.collection('feedback').where('status', '==', 'published').limit(1000).get();
  return snap.docs.map((doc) => toPublic(doc.id, doc.data()))
    .sort((a, b) => b.createdAt.localeCompare(a.createdAt)).slice(0, limit);
}

export async function listForAdmin(limit = 300): Promise<AdminFeedback[]> {
  const { db } = adminServices();
  const snap = await db.collection('feedback').orderBy('createdAt', 'desc').limit(limit).get();
  const authors = snap.empty ? [] : await db.getAll(...snap.docs.map((d) => db.doc(`feedbackAuthors/${d.id}`)));
  return snap.docs.map((doc, i) => {
    const a = authors[i]?.data();
    return {
      ...toPublic(doc.id, doc.data()),
      status: doc.data().status,
      author: a ? { uid: a.uid, displayName: a.displayName ?? '', username: a.username ?? '', department: a.department ?? null, role: a.role ?? '' } : null,
    };
  });
}

/** The newest feedback this student wrote, for the rate limit. */
export async function lastFeedbackAt(uid: string): Promise<number> {
  const snap = await adminServices().db.collection('feedbackAuthors').where('uid', '==', uid).get();
  return Math.max(0, ...snap.docs.map((d) => {
    const t = d.data().createdAt;
    return t instanceof Timestamp ? t.toMillis() : 0;
  }));
}

export async function createFeedback(author: { uid: string; role: string }, category: FeedbackCategory, text: string): Promise<string> {
  const { db } = adminServices();
  const user = (await db.doc(`users/${author.uid}`).get()).data() ?? {};
  const ref = db.collection('feedback').doc();
  const now = Timestamp.now();
  const batch = db.batch();
  batch.set(ref, { category, text, status: 'published' satisfies FeedbackStatus, createdAt: now, updatedAt: now });
  batch.set(db.doc(`feedbackAuthors/${ref.id}`), {
    uid: author.uid, role: author.role, createdAt: now,
    displayName: String(user.displayName ?? ''), username: String(user.username ?? ''),
    department: user.department ? String(user.department) : null,
  });
  await batch.commit();
  return ref.id;
}

export async function setStatus(id: string, status: FeedbackStatus): Promise<boolean> {
  const ref = adminServices().db.doc(`feedback/${id}`);
  if (!(await ref.get()).exists) return false;
  await ref.update({ status, updatedAt: Timestamp.now() });
  return true;
}

export async function deleteFeedback(id: string): Promise<void> {
  const { db } = adminServices();
  const batch = db.batch();
  batch.delete(db.doc(`feedback/${id}`));
  batch.delete(db.doc(`feedbackAuthors/${id}`));
  await batch.commit();
}

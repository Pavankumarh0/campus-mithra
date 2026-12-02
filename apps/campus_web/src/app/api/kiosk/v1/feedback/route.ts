import { handle, json } from '@/lib/server/http';
import { kioskRequest } from '@/lib/server/kiosk';
import { FEEDBACK_CATEGORIES, listPublished } from '@/lib/server/feedback';

// For the kiosk's AI: published student feedback, never who wrote it. The
// kiosk keeps it apart from the official knowledge base and says so when it
// answers ("Students have reported...").
export const GET = handle(async (req: Request) => {
  await kioskRequest(req, null);
  return json({ feedback: await listPublished(200), categories: FEEDBACK_CATEGORIES });
});

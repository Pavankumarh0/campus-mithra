import { handle, json, requireCaller } from '@/lib/server/http';
import { listForAdmin } from '@/lib/server/feedback';

// Administrators: every piece of feedback, hidden ones too, with who wrote it.
export const GET = handle(async (req: Request) => {
  await requireCaller(req, ['admin']);
  return json({ feedback: await listForAdmin() });
});

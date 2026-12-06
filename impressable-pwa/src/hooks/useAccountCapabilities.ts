import { useEffect, useState } from 'react';
import { useAuth } from '../contexts/AuthContext';
import { authFetchJson } from '../api/apiClient';

// What the server says about the signed-in account (GET /account-settings/capabilities):
// - the one switch per account: the dealer workspace and, since alpha M2.9, every page and menu entry
//   that is not part of the alpha;
// - the one support address, when the server has one (alpha M2.11).
// Several parts of each page ask (the bars, the rail, the tabs, the route guard, the report form), so
// the answer is fetched once per account and shared. A failed request is not kept: the next part to
// ask tries again.
interface Capabilities { dealer: boolean; support: string | null }
const asked = new Map<string, Promise<Capabilities>>();
function capabilities(owner: string): Promise<Capabilities> {
  let answer = asked.get(owner);
  if (!answer) {
    // Started inside a promise, so a request that throws at once is a failed answer and not a crashed page.
    answer = Promise.resolve()
      .then(() => authFetchJson<{ dealer_import: boolean; support_email?: string | null }>('/account-settings/capabilities'))
      .then(result => ({
        dealer: Boolean(result?.dealer_import),
        support: typeof result?.support_email === 'string' && result.support_email ? result.support_email : null,
      }));
    asked.set(owner, answer);
    answer.catch(() => { if (asked.get(owner) === answer) asked.delete(owner); });
  }
  return answer;
}
/** For tests: forget every answer. */
export function forgetAccountCapabilities() { asked.clear(); }

export function useAccountCapabilities() {
  const { user } = useAuth();
  const [known, setKnown] = useState<Capabilities & { owner: string }>();
  useEffect(() => {
    let active = true;
    setKnown(undefined);
    if (user) void capabilities(user.userId)
      .then(answer => { if (active && (answer.dealer || answer.support)) setKnown({ owner: user.userId, ...answer }); }).catch(() => {});
    return () => { active = false; };
  }, [user?.userId]);
  const mine = user && known?.owner === user.userId ? known : undefined;   // one account's answer is never another's
  return { dealerImport: Boolean(mine?.dealer), supportEmail: mine?.support ?? null };
}

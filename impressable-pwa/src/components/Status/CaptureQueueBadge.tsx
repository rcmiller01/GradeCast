import { useEffect, useState } from 'react';
import { useAuth } from '../../contexts/AuthContext';
import { listCaptureQueue } from '../../services/captureQueueService';

export function CaptureQueueBadge() {
  const { user } = useAuth();
  const [count, setCount] = useState<number>();
  useEffect(() => {
    let active = true; setCount(undefined);
    if (!user) return;
    const update = () => { if (document.visibilityState === 'visible') void listCaptureQueue('ready').then(list => {
      if (active) setCount((list.counts.ready ?? 0) + (list.counts.in_review ?? 0));
    }).catch(() => { if (active) setCount(undefined); }); };
    update(); const timer = window.setInterval(update, 30000);
    return () => { active = false; window.clearInterval(timer); };
  }, [user]);
  return count ? <span className="capture-queue-badge" aria-label={`${count} comics ready or in review`}>{count}</span> : null;
}

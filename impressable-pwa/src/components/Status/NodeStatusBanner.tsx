import { useNodeStatus } from '../../hooks/useNodeStatus';
import { useAccountCapabilities } from '../../hooks/useAccountCapabilities';
import { Activity } from 'lucide-react';
import './StatusIndicators.css';

// The pill on every page. With the dealer switch on it is the node's own status. For anyone else
// (alpha plan M2.9) it says one thing, and only when it is true: the service cannot be reached. It
// used to tell every account "Node: Online paranoid · 0.1.0", a mode nobody chose and a fixed number.
export function NodeStatusBanner() {
    const { status, isOnline, checked } = useNodeStatus();
    const { dealerImport } = useAccountCapabilities();

    if (!dealerImport) {
        if (isOnline || !checked) return null;      // nothing to say; and no alarm before the first answer
        return (
            <aside className="node-status node-status--offline" role="status">
                <Activity aria-hidden="true" />
                GradeCast cannot be reached right now. Check your connection; this page keeps trying by itself.
            </aside>
        );
    }
    return (
        <aside className={`node-status ${isOnline ? 'node-status--online' : 'node-status--offline'}`}>
            <Activity aria-hidden="true" />
            <strong>Node:</strong> {isOnline ? 'Online' : 'Offline'}
            {isOnline && status && (
                <span className="node-status__detail">
                    {status.mode} · {status.model_version}
                </span>
            )}
        </aside>
    );
}

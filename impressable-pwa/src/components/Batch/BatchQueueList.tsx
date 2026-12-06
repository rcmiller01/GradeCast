import { BatchResult } from '../../types/batch';

interface BatchQueueListProps {
    items: BatchResult[];
}

export function BatchQueueList({ items }: BatchQueueListProps) {
    if (items.length === 0) return null;

    return (
        <div className="cg-components-batch-batchqueuelist-1" >
            <h3 className="cg-components-batch-batchqueuelist-2" >Queue ({items.length})</h3>
            <ul className="cg-components-batch-batchqueuelist-3" >
                {items.map((item) => (
                    <li key={item.id} className="cg-components-batch-batchqueuelist-4" >
                        {item.fileName}
                    </li>
                ))}
            </ul>
        </div>
    );
}

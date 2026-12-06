/**
 * ProGate — blurs content behind a "Pro" upgrade CTA.
 *
 * Shows a blurred placeholder with an overlaid badge that links
 * to the upgrade page. Free users see the shape of the data
 * (teasing value) but can't read it.
 */

interface ProGateProps {
    /** The real content to show for Pro users */
    children: React.ReactNode;
    /** If true, show real content; if false, blur it */
    isPro: boolean;
    /** Short label on the upgrade badge (default: "Pro") */
    label?: string;
    /** Use block layout instead of inline (for full-width content like charts) */
    block?: boolean;
}

export function ProGate({ children, isPro, label = 'Pro', block = false }: ProGateProps) {
    if (isPro) {
        return <>{children}</>;
    }

    const Tag = block ? 'div' : 'span';

    return (
        <Tag className="cg-components-scan-progate-1" style={{ display: block ? 'block' : 'inline-flex', alignItems: block ? undefined : 'center' }}>
            <Tag
                aria-hidden
                className="cg-components-scan-progate-2" style={{ display: block ? 'block' : undefined }}
            >
                {children}
            </Tag>
            <span className="cg-components-scan-progate-3"
                title="Upgrade to Pro to unlock"
            >
                {label}
            </span>
        </Tag>
    );
}

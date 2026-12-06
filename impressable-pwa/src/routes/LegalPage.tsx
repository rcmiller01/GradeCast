// The Terms of Use and the Privacy Notice as the server holds them (alpha plan M1.6). The text comes
// from the API so the web app and the phone apps show the same words and the same version.
import { useEffect, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { legalDocument, type LegalDocument } from '../api/accountApi';

/** Headings (#, ##), bullet lists (-) and paragraphs. Nothing else is needed and nothing is run as HTML. */
function blocks(text: string): JSX.Element[] {
    return text.split(/\n\s*\n/).map((block, index) => {
        const lines = block.split('\n').map(line => line.trim()).filter(Boolean);
        if (!lines.length) return <span key={index} />;
        if (lines[0].startsWith('## ')) return <h2 key={index}>{lines[0].slice(3)}</h2>;
        if (lines[0].startsWith('# ')) return <h1 key={index}>{lines[0].slice(2)}</h1>;
        if (lines.every(line => line.startsWith('- '))) return <ul key={index}>{lines.map((line, item) => <li key={item}>{line.slice(2)}</li>)}</ul>;
        return <p key={index}>{lines.join(' ')}</p>;
    });
}

export function LegalPage() {
    const { name = '' } = useParams();
    const [loaded, setLoaded] = useState<{ name: string; document?: LegalDocument; error?: string }>();
    useEffect(() => {
        let current = true;
        setLoaded(undefined);
        legalDocument(name).then(document => { if (current) setLoaded({ name, document }); })
            .catch(() => { if (current) setLoaded({ name, error: 'This document could not be loaded.' }); });
        return () => { current = false; };
    }, [name]);
    const document = loaded?.name === name ? loaded.document : undefined;
    return <article className="cg-legal">
        {!loaded && <p role="status">Loading…</p>}
        {loaded?.error && <p role="alert">{loaded.error}</p>}
        {document && <>
            <p className="cg-legal-meta">Version {document.version}{document.status !== 'final' && ' · draft, not in force'}</p>
            {blocks(document.text ?? '')}
        </>}
        <p><Link to="/auth">Back to sign in</Link></p>
    </article>;
}

// A comic's market value from PriceCharting, on the comic's own page (2026-11-14).
//
// Robert's plan: he picks which PriceCharting comic is his; the card shows PriceCharting's price at the
// published grade below his locked grade, the one above, and their average, which is the comic's value.
// At or below 2.0 the price is set at 2.0 and the card says so. PriceCharting's grade ladder is stated
// under the prices. Accounts the node does not list never see the card (the call answers "not found").
// Robert, 14 Nov: the pick is by cover, beside his own front photo ("especially when we consider modern variants
// the image is going to be a big differentiator in price"). The node puts the covers closest to his photo first;
// same-art editions (newsstand, direct) look alike, so the card says to check the barcode box.
import { useCallback, useEffect, useState } from 'react';
import { marketValueApi, type MarketValueAnswer, type Named } from '../api/marketValueApi';
import { MarketValueChart } from './MarketValueChart';
import './MarketValueCard.css';

const money = (value: number) => new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' }).format(value);
const fetchedOn = (iso: string) => new Intl.DateTimeFormat('en-US', { year: 'numeric', month: 'short', day: 'numeric' }).format(new Date(iso));

function namedText(named: Named): string {
    if (named.state === 'named') {
        const edition = named.edition ? ` (${named.edition})` : '';
        return `Your comic is now named ${named.title} #${named.issue_number}${named.year ? `, ${named.year}` : ''}${edition}, from the Grand Comics Database.`;
    }
    if (named.state === 'unavailable') return 'The Grand Comics Database could not be reached, so your comic\'s name was left as it is.';
    return 'The Grand Comics Database has no single issue for this pick, so your comic\'s name was left as it is.';
}

// Robert, 14 Nov: the pick names the comic ("yes, build it with the GCD lookup"). The node writes GCD's name as the
// owner's correction; the page around this card reloads the comic (onRenamed) so its title shows the new name.
export function MarketValueCard({ itemId, yourCover, onRenamed }: { itemId: string; yourCover?: string; onRenamed?: () => void }) {
    const [answer, setAnswer] = useState<MarketValueAnswer | null | undefined>(undefined);
    const [query, setQuery] = useState('');
    const [picking, setPicking] = useState(false);
    const [busy, setBusy] = useState(false);
    const [problem, setProblem] = useState('');
    const [named, setNamed] = useState<Named | null>(null);

    const take = useCallback((next: MarketValueAnswer | null) => {
        setAnswer(next);
        if (next) setQuery(next.match.query);
    }, []);

    useEffect(() => {
        let live = true;
        marketValueApi.get(itemId).then(next => { if (live) take(next); }).catch(() => { if (live) setAnswer(null); });
        return () => { live = false; };
    }, [itemId, take]);

    if (!answer) return null;          // loading, or this account does not see PriceCharting values

    const run = async (work: () => Promise<MarketValueAnswer>, thenPick = false) => {
        setBusy(true); setProblem('');
        try { take(await work()); setPicking(thenPick); } catch (error) { setProblem(error instanceof Error ? error.message : 'Something went wrong.'); }
        finally { setBusy(false); }
    };
    const { match, value } = answer;
    const choosing = picking || match.state !== 'matched';

    return <section className="market-value" aria-label="Market value">
        <h2>Market value <span className="market-value__source">PriceCharting</span></h2>

        {match.state === 'matched' && value && <>
            <dl className="market-value__lines">
                {value.exact || value.low_grade === value.high_grade   /* a price on one side only is listed once (15 Nov) */
                    ? <><dt>At {value.low_grade}</dt><dd>{money(value.low)}</dd></>
                    : <>
                        <dt>At {value.low_grade}{value.floored ? '' : ' (below)'}</dt><dd>{money(value.low)}</dd>
                        {!value.floored && <><dt>At {value.high_grade} (above)</dt><dd>{money(value.high)}</dd></>}
                    </>}
                <dt className="market-value__average">{value.low_grade === value.high_grade ? 'Your value' : 'Average, your value'}</dt><dd className="market-value__average">{money(value.average)}</dd>
            </dl>
            {value.floored && <p className="market-value__note" role="note">
                Your grade is {value.grade}. PriceCharting's lowest graded price is at {value.low_grade}, so the price is set at {value.low_grade}.
            </p>}
            {value.one_side && <p className="market-value__note" role="note">
                PriceCharting has no price within 1 point on the other side of your {value.grade}, so only the {value.low_grade} price is used.
            </p>}
            <p className="market-value__note" role="note">
                PriceCharting publishes prices at {value.published_grades.join(', ')} for this comic. Their 4.0, 6.0 and 8.0 prices also
                cover 4.5, 6.5 and 8.5. Your locked grade is {value.grade}; the value is the average of the published grade below and above it.
            </p>
        </>}
        {match.state === 'matched' && value && <MarketValueChart history={answer.history ?? []} />}
        {match.state === 'matched' && !value && (answer.no_price
            ? <p role="note">No price listed: PriceCharting's nearest graded price is at {answer.no_price.nearest_grade}, more than 1 point from your {answer.no_price.grade}.</p>
            : <p>No value yet: this comic has no locked grade, or PriceCharting has no graded prices for it.</p>)}
        {match.state === 'matched' && <p className="market-value__matched">
            {match.product_image && <img className="market-value__matched-cover" src={match.product_image} alt="" referrerPolicy="no-referrer" />}
            Matched to <strong>{match.product_name}</strong>{match.matched_by === 'auto' ? ' (the only exact match)' : ''}
            {value?.fetched_at && <> · prices from {fetchedOn(value.fetched_at)}</>}
        </p>}
        {match.state === 'no_match' && !picking && <p>You said none of PriceCharting's comics is this one.</p>}

        {choosing && <div className="market-value__pick">
            {match.candidates.length > 0 && <>
                <p className="market-value__ask">Which cover is yours?</p>
                {match.candidates.some(c => c.closest) && match.candidates.filter(c => c.closest).length > 1 && <p className="market-value__note" role="note">
                    The marked covers have the same art as your photo. Editions such as newsstand and direct differ in the barcode box: compare it with yours.
                </p>}
                <div className="market-value__grid">
                    {yourCover && <figure className="market-value__tile market-value__tile--yours">
                        <img src={yourCover} alt="Your cover" />
                        <figcaption>Your cover</figcaption>
                    </figure>}
                    {match.candidates.map(candidate => <figure key={candidate.product_id}
                        className={`market-value__tile${candidate.closest ? ' market-value__tile--closest' : ''}`}>
                        {candidate.image
                            ? <img src={candidate.image} alt={`Cover of ${candidate.product_name}`} loading="lazy" referrerPolicy="no-referrer" />
                            : <div className="market-value__no-cover">No cover on PriceCharting</div>}
                        <figcaption>
                            {candidate.closest && <span className="market-value__badge">Closest to your photo</span>}
                            <span>{candidate.product_name}</span>
                            <button type="button" className="market-value__button" disabled={busy}
                                aria-label={`This is my comic: ${candidate.product_name}`}
                                onClick={() => void run(async () => {
                                const next = await marketValueApi.choose(itemId, candidate.product_id);
                                setNamed(next.named ?? null);
                                if (next.named?.state === 'named') onRenamed?.();
                                return next;
                            })}>This one</button>
                        </figcaption>
                    </figure>)}
                </div>
                {match.candidates.every(c => c.image === null) && match.searched_at && <button type="button" className="market-value__button"
                    disabled={busy} onClick={() => void run(() => marketValueApi.search(itemId, match.query), true)}>Show the covers</button>}
                <button type="button" className="market-value__button market-value__button--quiet" disabled={busy}
                    onClick={() => void run(() => marketValueApi.choose(itemId, null))}>None of these</button>
            </>}
            {match.searched_at && match.candidates.length === 0 && <p>PriceCharting found no comics for that search. Try other words.</p>}
            <form onSubmit={event => { event.preventDefault(); void run(() => marketValueApi.search(itemId, query), true); }}>
                <label htmlFor={`market-value-query-${itemId}`}>{match.candidates.length ? 'Not here? Search by name' : 'Find it on PriceCharting'}</label>
                <div className="market-value__search">
                    <input id={`market-value-query-${itemId}`} maxLength={200} value={query} onChange={event => setQuery(event.target.value)} />
                    <button type="submit" className="market-value__button" disabled={busy || !query.trim()}>Search</button>
                </div>
            </form>
        </div>}

        {match.state === 'matched' && <div className="market-value__actions">
            <button type="button" className="market-value__button" disabled={busy} onClick={() => void run(() => marketValueApi.refresh(itemId))}>Get today's prices</button>
            {!picking && <button type="button" className="market-value__button market-value__button--quiet" disabled={busy} onClick={() => setPicking(true)}>Not my comic? Change</button>}
        </div>}
        {named && <p role="status" className="market-value__note">
            {namedText(named)}{named.state === 'named' && <> GCD data is <a href="https://creativecommons.org/licenses/by-sa/4.0/" target="_blank" rel="noreferrer">CC BY-SA 4.0</a> (<a href="https://www.comics.org/" target="_blank" rel="noreferrer">comics.org</a>).</>}
        </p>}
        {problem && <p role="alert" className="market-value__problem">{problem}</p>}
    </section>;
}

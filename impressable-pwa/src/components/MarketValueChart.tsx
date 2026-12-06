// The comic's value over time, on its own page (15 Nov). Robert: "now do the average price chart".
// One point a day from the node (market_values.history): the average of PriceCharting's published prices around the
// comic's locked grade, read each morning at 04:00. Drawn from the second day on; the first and latest value, the high,
// the low and the change are said in words too, for anyone who cannot see the line.
import type { MarketPoint } from '../api/marketValueApi';

const money = (value: number) => new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' }).format(value);
const dayOf = (date: string) => {
    const [y, m, d] = date.split('-').map(Number);
    return new Intl.DateTimeFormat('en-US', { year: 'numeric', month: 'short', day: 'numeric' }).format(new Date(y, m - 1, d));
};

const WIDTH = 320;
const HEIGHT = 120;
const PAD = 8;

export function MarketValueChart({ history }: { history: MarketPoint[] }) {
    if (history.length === 0) return null;
    if (history.length === 1) {
        return <p className="market-value__note">The chart starts with a second day of prices. Prices are read every morning.</p>;
    }
    const first = history[0];
    const last = history[history.length - 1];
    const values = history.map(point => point.average);
    const high = Math.max(...values);
    const low = Math.min(...values);
    const span = high - low || 1;               // a flat line sits in the middle
    const x = (i: number) => PAD + (i * (WIDTH - 2 * PAD)) / (history.length - 1);
    const y = (v: number) => (high === low ? HEIGHT / 2 : PAD + ((high - v) * (HEIGHT - 2 * PAD)) / span);
    const line = history.map((point, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)},${y(point.average).toFixed(1)}`).join(' ');
    const change = Math.round((last.average - first.average) * 100) / 100;
    const since = dayOf(first.date);
    const changeText = change > 0 ? `Up ${money(change)} since ${since}` : change < 0 ? `Down ${money(-change)} since ${since}` : `No change since ${since}`;

    return <figure className="market-chart">
        <svg viewBox={`0 0 ${WIDTH} ${HEIGHT}`} role="img" className="market-chart__plot"
            aria-label={`Your value from ${since} (${money(first.average)}) to ${dayOf(last.date)} (${money(last.average)})`}>
            <path className="market-chart__line" d={line} />
            {history.map((point, i) => <circle key={point.date} className="market-chart__point" cx={x(i)} cy={y(point.average)} r={2.5}>
                <title>{`${dayOf(point.date)}: ${money(point.average)}`}</title>
            </circle>)}
        </svg>
        <figcaption className="market-chart__caption">
            <span className={`market-chart__change${change > 0 ? ' market-chart__change--up' : change < 0 ? ' market-chart__change--down' : ''}`}>{changeText}</span>
            <span>High {money(high)}</span>
            <span>Low {money(low)}</span>
        </figcaption>
    </figure>;
}

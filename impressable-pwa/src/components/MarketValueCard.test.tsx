// PriceCharting's value on a comic's own page (2026-11-14). Robert's plan: he picks the PriceCharting
// comic; the card shows the published price at the grade below his locked grade, the grade above, and
// their average (the value); at or below 2.0 the price is set at 2.0 and the card says so.
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MarketValueCard } from './MarketValueCard';
import type { MarketValueAnswer } from '../api/marketValueApi';

const api = vi.hoisted(() => ({ get: vi.fn(), search: vi.fn(), choose: vi.fn(), refresh: vi.fn(), list: vi.fn() }));
vi.mock('../api/marketValueApi', () => ({ marketValueApi: api }));

const candidates = [
    { product_id: '3470779', product_name: 'Uncanny X-Men [Newsstand] #241 (1989)', series: 'Uncanny X-Men', edition: 'Newsstand', issue: '241', year: 1989,
      image: 'https://storage.googleapis.com/images.pricecharting.com/aa/240.jpg', likeness: 71, closest: true },
    { product_id: '2317611', product_name: 'Uncanny X-Men #241 (1989)', series: 'Uncanny X-Men', edition: null, issue: '241', year: 1989,
      image: 'https://storage.googleapis.com/images.pricecharting.com/bb/240.jpg', likeness: 64, closest: true },
    { product_id: '2517968', product_name: 'X-Men: Legacy #241 (2010)', series: 'X-Men: Legacy', edition: null, issue: '241', year: 2010,
      image: null, likeness: null, closest: false },
];
const unmatched: MarketValueAnswer = { source: 'pricecharting', value: null, match: {
    state: 'candidates', query: 'X-MEN 241', candidates, product_id: null, product_name: null, product_image: null, has_front_photo: true,
    matched_by: null, searched_at: '2026-11-14T10:00:00Z' } };
const value = (over = {}) => ({ source: 'pricecharting' as const, product_id: '2317611', grade: '6.5', low_grade: '6.0', low: 20.72,
    high_grade: '8.0', high: 53.18, average: 36.95, floored: false, exact: false, one_side: false, ungraded: 8.4,
    published_grades: ['2.0', '3.0', '4.0', '6.0', '8.0', '9.0'], fetched_at: '2026-11-14T10:01:00Z', ...over });
const matched = (over = {}): MarketValueAnswer => ({ source: 'pricecharting', value: value(over), match: {
    ...unmatched.match, state: 'matched', product_id: '2317611', product_name: 'Uncanny X-Men #241 (1989)', product_image: 'https://storage.googleapis.com/images.pricecharting.com/bb/240.jpg', matched_by: 'owner' } });

beforeEach(() => vi.clearAllMocks());

describe('the market value card', () => {
    it('shows nothing to an account that may not see PriceCharting values', async () => {
        api.get.mockResolvedValue(null);
        const { container } = render(<MarketValueCard itemId="c1" />);
        await waitFor(() => expect(api.get).toHaveBeenCalledWith('c1'));
        expect(container).toBeEmptyDOMElement();
    });

    it('offers the closest comics and keeps the pick', async () => {
        api.get.mockResolvedValue(unmatched);
        api.choose.mockResolvedValue(matched());
        render(<MarketValueCard itemId="c1" />);
        expect(await screen.findByText('Which cover is yours?')).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'This is my comic: Uncanny X-Men #241 (1989)' }));
        await waitFor(() => expect(api.choose).toHaveBeenCalledWith('c1', '2317611'));
        expect(await screen.findByText('$36.95')).toBeInTheDocument();
    });

    it('shows the grade below, the grade above and their average, and the ladder note', async () => {
        api.get.mockResolvedValue(matched());
        render(<MarketValueCard itemId="c1" />);
        expect(await screen.findByText('At 6.0 (below)')).toBeInTheDocument();
        expect(screen.getByText('$20.72')).toBeInTheDocument();
        expect(screen.getByText('At 8.0 (above)')).toBeInTheDocument();
        expect(screen.getByText('$53.18')).toBeInTheDocument();
        expect(screen.getByText('Average, your value')).toBeInTheDocument();
        expect(screen.getByText('$36.95')).toBeInTheDocument();
        expect(screen.getByText(/publishes prices at 2.0, 3.0, 4.0, 6.0, 8.0, 9.0/)).toBeInTheDocument();
        expect(screen.getByText(/Matched to/)).toHaveTextContent('Uncanny X-Men #241 (1989)');
    });

    it('says the price is set at 2.0 for a grade at or below it', async () => {
        api.get.mockResolvedValue(matched({ grade: '0.5', low_grade: '2.0', high_grade: '2.0', low: 6, high: 6, average: 6, floored: true }));
        render(<MarketValueCard itemId="c1" />);
        expect(await screen.findByText(/Your grade is 0.5\. .*so the price is set at 2.0\./)).toBeInTheDocument();
        expect(screen.queryByText(/\(above\)/)).toBeNull();
    });

    it('searches with the owner\'s words and says none of these', async () => {
        api.get.mockResolvedValue(unmatched);
        api.search.mockResolvedValue(unmatched);
        api.choose.mockResolvedValue({ ...unmatched, match: { ...unmatched.match, state: 'no_match', candidates: [] } });
        render(<MarketValueCard itemId="c1" />);
        fireEvent.change(await screen.findByLabelText('Not here? Search by name'), { target: { value: 'uncanny x-men 241' } });
        fireEvent.click(screen.getByRole('button', { name: 'Search' }));
        await waitFor(() => expect(api.search).toHaveBeenCalledWith('c1', 'uncanny x-men 241'));
        fireEvent.click(await screen.findByRole('button', { name: 'None of these' }));
        await waitFor(() => expect(api.choose).toHaveBeenCalledWith('c1', null));
    });

    it('puts the owner\'s cover beside PriceCharting\'s covers, marks the closest and says to check the barcode box', async () => {
        api.get.mockResolvedValue(unmatched);
        render(<MarketValueCard itemId="c1" yourCover="blob:mine" />);
        expect(await screen.findByAltText('Your cover')).toHaveAttribute('src', 'blob:mine');
        expect(screen.getByAltText('Cover of Uncanny X-Men [Newsstand] #241 (1989)')).toHaveAttribute('src', candidates[0].image);
        expect(screen.getByAltText('Cover of Uncanny X-Men #241 (1989)')).toHaveAttribute('src', candidates[1].image);
        expect(screen.getAllByText('Closest to your photo')).toHaveLength(2);
        expect(screen.getByText('No cover on PriceCharting')).toBeInTheDocument();
        expect(screen.getByText(/differ in the barcode box/)).toBeInTheDocument();
    });

    it('offers to show the covers for a search made before covers were kept', async () => {
        const old = { ...unmatched, match: { ...unmatched.match, candidates: candidates.map(c => ({ ...c, image: null, likeness: null, closest: false })) } };
        api.get.mockResolvedValue(old);
        api.search.mockResolvedValue(unmatched);
        render(<MarketValueCard itemId="c1" />);
        fireEvent.click(await screen.findByRole('button', { name: 'Show the covers' }));
        await waitFor(() => expect(api.search).toHaveBeenCalledWith('c1', 'X-MEN 241'));
        expect(await screen.findByAltText('Cover of Uncanny X-Men #241 (1989)')).toBeInTheDocument();
    });

    it('shows the matched cover next to the match', async () => {
        api.get.mockResolvedValue(matched());
        const { container } = render(<MarketValueCard itemId="c1" />);
        await screen.findByText(/Matched to/);
        expect(container.querySelector('.market-value__matched-cover')).toHaveAttribute('src', 'https://storage.googleapis.com/images.pricecharting.com/bb/240.jpg');
    });

    it('lists no price when no published grade is within 1 point, and names the nearest', async () => {
        api.get.mockResolvedValue({ ...matched(), value: null, no_price: { grade: '0.5', nearest_grade: '7.0' } });
        render(<MarketValueCard itemId="c1" />);
        expect(await screen.findByText(/No price listed: PriceCharting's nearest graded price is at 7.0, more than 1 point from your 0.5/)).toBeInTheDocument();
        expect(screen.queryByText(/\$/)).toBeNull();
    });

    it('says when only one side was within 1 point', async () => {
        api.get.mockResolvedValue(matched({ grade: '6.5', low_grade: '6.0', high_grade: '6.0', low: 20.72, high: 20.72, average: 20.72, one_side: true }));
        render(<MarketValueCard itemId="c1" />);
        expect(await screen.findByText(/no price within 1 point on the other side of your 6.5, so only the 6.0 price is used/)).toBeInTheDocument();
        expect(screen.getByText('Your value')).toBeInTheDocument();
        // 15 Nov: the one price is listed once, not as "(below)" and again as "(above)".
        expect(screen.getAllByText(/^At 6\.0/)).toHaveLength(1);
    });

    it('says the pick named the comic from GCD and asks the page to reload the name', async () => {
        api.get.mockResolvedValue(unmatched);
        api.choose.mockResolvedValue({ ...matched(), named: { state: 'named', gcd_issue_id: 1352340, title: 'The Uncanny X-Men', issue_number: '241', publisher: 'Marvel', year: 1989, edition: 'Newsstand' } });
        const renamed = vi.fn();
        render(<MarketValueCard itemId="c1" onRenamed={renamed} />);
        fireEvent.click(await screen.findByRole('button', { name: 'This is my comic: Uncanny X-Men [Newsstand] #241 (1989)' }));
        expect(await screen.findByText(/Your comic is now named The Uncanny X-Men #241, 1989 \(Newsstand\), from the Grand Comics Database/)).toBeInTheDocument();
        expect(screen.getByRole('link', { name: 'CC BY-SA 4.0' })).toBeInTheDocument();
        expect(renamed).toHaveBeenCalledTimes(1);
    });

    it('says the name was left alone when GCD has no single issue, and does not reload', async () => {
        api.get.mockResolvedValue(unmatched);
        api.choose.mockResolvedValue({ ...matched(), named: { state: 'not_found' } });
        const renamed = vi.fn();
        render(<MarketValueCard itemId="c1" onRenamed={renamed} />);
        fireEvent.click(await screen.findByRole('button', { name: 'This is my comic: Uncanny X-Men #241 (1989)' }));
        expect(await screen.findByText(/has no single issue for this pick, so your comic's name was left as it is/)).toBeInTheDocument();
        expect(renamed).not.toHaveBeenCalled();
    });
});

// The average price chart (15 Nov). Robert: "now do the average price chart". One point a day from the node's history;
// drawn from two days on, with the first and latest value and the change between them in words.
describe('the average price chart', () => {
    const withHistory = (history: { date: string; average: number }[]) => ({ ...matched(), history });

    it('draws the value over the days with the change since the first day', async () => {
        api.get.mockResolvedValue(withHistory([
            { date: '2026-11-14', average: 36.95 }, { date: '2026-11-15', average: 35.5 }, { date: '2026-11-16', average: 40 },
        ]));
        const { container } = render(<MarketValueCard itemId="c1" />);
        const chart = await screen.findByRole('img', { name: /Your value from Nov 14, 2026 \(\$36\.95\) to Nov 16, 2026 \(\$40\.00\)/ });
        expect(chart.tagName.toLowerCase()).toBe('svg');
        expect(container.querySelectorAll('.market-chart__point')).toHaveLength(3);
        expect(screen.getByText('Up $3.05 since Nov 14, 2026')).toBeInTheDocument();
        expect(screen.getByText('High $40.00')).toBeInTheDocument();
        expect(screen.getByText('Low $35.50')).toBeInTheDocument();
    });

    it('says when the chart starts while there is only one day of prices', async () => {
        api.get.mockResolvedValue(withHistory([{ date: '2026-11-15', average: 36.95 }]));
        render(<MarketValueCard itemId="c1" />);
        expect(await screen.findByText(/The chart starts with a second day of prices/)).toBeInTheDocument();
        expect(screen.queryByRole('img', { name: /Your value from/ })).toBeNull();
    });

    it('says the value held when it did not change', async () => {
        api.get.mockResolvedValue(withHistory([{ date: '2026-11-14', average: 20 }, { date: '2026-11-15', average: 20 }]));
        render(<MarketValueCard itemId="c1" />);
        expect(await screen.findByText('No change since Nov 14, 2026')).toBeInTheDocument();
    });
});

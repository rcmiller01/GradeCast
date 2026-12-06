/**
 * The first page a signed-out visitor sees (alpha plan M2.9).
 *
 * It says what the alpha does and offers the two things a visitor can do: sign in, or join with an
 * invite code. A signed-in person is taken to their collection. It replaced a marketing page that
 * promised market data, an ROI calculator, pressing prices and marketplace listings, with nine links
 * that went nowhere.
 */

import { useEffect } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { useAuth } from '../contexts/AuthContext';
import './LandingPage.css';

export function LandingPage() {
    const { user, loading } = useAuth();
    const navigate = useNavigate();

    useEffect(() => {
        if (!loading && user) {
            navigate('/collection/list', { replace: true });
        }
    }, [loading, user, navigate]);

    if (loading) return null;
    if (user) return null;

    return (
        <div className="landing">
            <header className="landing__top">
                <span className="landing__wordmark">Grade<strong>Cast</strong></span>
                <span className="landing__tag">Alpha, by invitation</span>
            </header>

            <main className="landing__main">
                <h1>Grade your comics from photographs</h1>
                <p className="landing__lead">
                    GradeCast looks at photographs of a comic and marks the damage it finds. Then you check
                    what it marked. Your grade comes from what you kept, corrected and added.
                </p>

                <p className="landing__actions">
                    <Link to="/auth" className="landing__button landing__button--primary">Sign in</Link>
                    <Link to="/auth?mode=signup" className="landing__button">I have an invite code</Link>
                </p>
                <p className="landing__invite">The alpha is open to people with an invite code. Your first comics are graded at no cost to you; Settings shows how many you have left.</p>

                <ol className="landing__steps">
                    <li>
                        <h2>Photograph it</h2>
                        <p>The front and back cover, flat. Angled shots and the centerfold help, and are optional.</p>
                    </li>
                    <li>
                        <h2>Check what it found</h2>
                        <p>It marks damage such as spine ticks, corner wear, tears and creases. You keep, correct or reject each mark, and add what it missed.</p>
                    </li>
                    <li>
                        <h2>Keep a record</h2>
                        <p>The comic goes into your collection with its grade and its defects. You can keep a wantlist and export everything.</p>
                    </li>
                </ol>

                <aside className="landing__limits" role="note" aria-label="What this is not">
                    <p><strong>This is decision support, not a certified grade.</strong></p>
                    <p>It does not yet look for stains, foxing, surface wear, fading and water damage. You check those by eye. It does not check the inside of the comic beyond the centerfold, or restoration.</p>
                </aside>

            </main>

            <footer className="landing__foot">
                <Link to="/legal/terms">Terms of Use</Link>
                <Link to="/legal/privacy">Privacy Notice</Link>
            </footer>
        </div>
    );
}

export default LandingPage;

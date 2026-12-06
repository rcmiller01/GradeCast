import { Link, useNavigate } from 'react-router-dom';
import { useAuth } from '../../contexts/AuthContext';
import { useState } from 'react';

export function Header() {
    const { user, email, signOut } = useAuth();
    const navigate = useNavigate();
    const [showTools, setShowTools] = useState(false);

    const handleSignOut = async () => {
        await signOut();
        navigate('/');
    };

    return (
        <header className="cg-components-layout-header-1" >
            <h1 className="cg-components-layout-header-2" >GradeCast</h1>
            <nav className="cg-components-layout-header-3" >
                <Link to="/scan" className="cg-components-layout-header-4" >Scan</Link>
                <Link to="/bulk-import" className="cg-components-layout-header-5" >Bulk Import</Link>
                <Link to="/audit" className="cg-components-layout-header-6" >Audit</Link>
                <Link to="/history" className="cg-components-layout-header-7" >History</Link>
                <Link to="/collection" className="cg-components-layout-header-8" >Collection</Link>
                <Link to="/inventory" className="cg-components-layout-header-9" >Inventory</Link>
                <Link to="/wantlist" className="cg-components-layout-header-10" >Wantlist</Link>

                {/* Tools Dropdown */}
                <div
                    className="cg-components-layout-header-11"
                    onMouseEnter={() => setShowTools(true)}
                    onMouseLeave={() => setShowTools(false)}
                >
                    <span className="cg-components-layout-header-12" >
                        Tools ▾
                    </span>
                    {showTools && (
                        <div className="cg-components-layout-header-13" >
                            <Link to="/roi" className="cg-components-layout-header-14" >
                                ROI Calculator
                            </Link>
                            <Link to="/listing" className="cg-components-layout-header-15" >
                                Quick Listing
                            </Link>
                            <Link to="/pressing" className="cg-components-layout-header-16" >
                                Pressing Services
                            </Link>
                        </div>
                    )}
                </div>

                <Link to="/settings" className="cg-components-layout-header-17" >Settings</Link>

                {/* Upgrade CTA */}
                <Link to="/upgrade" className="cg-components-layout-header-18" >
                    PRO
                </Link>

                {user ? (
                    <div className="cg-components-layout-header-19" >
                        <span className="cg-components-layout-header-21" >
                            {email?.split('@')[0] || 'User'}
                        </span>
                        <button
                            onClick={handleSignOut}
                            className="cg-components-layout-header-22"
                        >
                            Sign Out
                        </button>
                    </div>
                ) : (
                    <Link to="/auth" className="cg-components-layout-header-23" >
                        Sign In
                    </Link>
                )}
            </nav>
        </header>
    );
}

import { ReactNode } from 'react';
import { Navigate, useLocation } from 'react-router-dom';
import { useAuth } from '../../contexts/AuthContext';
import { devAuthFallbackAllowed } from '../../auth/authMode';
import { signInPath } from '../../auth/nextPage';

interface ProtectedRouteProps {
    children: ReactNode;
    fallback?: string;
}

export function ProtectedRoute({
    children,
    fallback = '/auth',
}: ProtectedRouteProps) {
    const { user, loading } = useAuth();
    const location = useLocation();

    if (loading) {
        return (
            <div className="cg-components-auth-protectedroute-1" >
                Loading...
            </div>
        );
    }

    if (!user && !devAuthFallbackAllowed()) {
        // Remember the page that was asked for, so a link from an email still opens it after sign-in.
        return <Navigate to={signInPath(location.pathname + location.search, fallback)} replace />;
    }

    return <>{children}</>;
}

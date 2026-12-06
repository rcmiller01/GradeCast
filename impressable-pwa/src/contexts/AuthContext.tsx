import {
    createContext,
    useContext,
    useEffect,
    useState,
    useCallback,
    ReactNode,
} from 'react';
import {
    AUTH_API_BASE_URL,
    sessionGeneration,
    assertSession,
    bindSessionOwner,
    subscribeSessionChanges,
    getOrRefreshAccessToken,
    loginWithPassword,
    loginWithProvider,
    logoutSession,
    type SignedInProfile,
} from '../auth/session';

export interface AuthUser {
    userId: string;
    username: string;
}

interface AuthContextType {
    user: AuthUser | null;
    email: string | null;
    loading: boolean;
    signIn: (email: string, password: string) => Promise<void>;
    /** Google or Apple (M5b): the contract's request body; refusals throw SignInRefusedError (409 signup_required included). */
    signInWithProvider: (provider: 'google' | 'apple', body: Record<string, unknown>) => Promise<void>;
    signOut: () => Promise<void>;
    getAccessToken: () => Promise<string | null>;
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);

export function AuthProvider({ children }: { children: ReactNode }) {
    const [user, setUser] = useState<AuthUser | null>(null);
    const [email, setEmail] = useState<string | null>(null);
    const [loading, setLoading] = useState(true);

    const checkUser = useCallback(async () => {
        const expected = sessionGeneration();
        try {
            const token = await getOrRefreshAccessToken();
            assertSession(expected);
            if (!token) throw new Error('No active session');
            const response = await fetch(`${AUTH_API_BASE_URL}/api/auth/me`, {
                credentials: 'include',
                headers: { Authorization: `Bearer ${token}` },
            });
            if (!response.ok) throw new Error('Session rejected');
            const profile = (await response.json()) as {
                sub: string;
                email: string;
                username?: string | null;
            };
            assertSession(expected);
            bindSessionOwner(expected, profile.sub);
            setUser({
                userId: profile.sub,
                username: profile.username ?? profile.email,
            });
            setEmail(profile.email);
        } catch {
            if (expected !== sessionGeneration()) return;
            setUser(null);
            setEmail(null);
        } finally {
            if (expected === sessionGeneration()) setLoading(false);
        }
    }, []);

    useEffect(() => {
        void checkUser();
    }, [checkUser]);

    // Another tab signing in changes the shared cookie: re-check who this tab belongs to rather
    // than staying signed out. Own-tab transitions and sign-outs just clear the visible account.
    useEffect(() => subscribeSessionChanges(({ external, refreshAllowed }) => {
        setUser(null);
        setEmail(null);
        if (external && refreshAllowed) {
            setLoading(true);
            void checkUser();
        } else {
            setLoading(false);
        }
    }), [checkUser]);

    const adopt = async (login: Promise<SignedInProfile>) => {
        const expected = sessionGeneration();
        try {
            const profile = await login;
            assertSession(expected);
            setUser({
                userId: profile.sub,
                username: profile.username ?? profile.email,
            });
            setEmail(profile.email);
        } finally {
            if (expected === sessionGeneration()) setLoading(false);
        }
    };
    const signIn = async (loginEmail: string, password: string) => {
        setUser(null);
        setEmail(null);
        await adopt(loginWithPassword(loginEmail, password));
    };
    const signInWithProvider = async (provider: 'google' | 'apple', body: Record<string, unknown>) => {
        setUser(null);
        setEmail(null);
        await adopt(loginWithProvider(provider, body));
    };

    const signOut = async () => {
        setUser(null);
        setEmail(null);
        setLoading(false);
        await logoutSession();
    };

    const getAccessToken = async (): Promise<string | null> => {
        return getOrRefreshAccessToken();
    };

    return (
        <AuthContext.Provider
            value={{ user, email, loading, signIn, signInWithProvider, signOut, getAccessToken }}
        >
            {children}
        </AuthContext.Provider>
    );
}

export function useAuth() {
    const context = useContext(AuthContext);
    if (context === undefined) {
        throw new Error('useAuth must be used within an AuthProvider');
    }
    return context;
}

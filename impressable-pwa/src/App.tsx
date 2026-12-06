import { useEffect, useState } from 'react';
import { BrowserRouter, Routes, Route, Navigate, useLocation } from 'react-router-dom';
import { AppLayout as ProductLayout } from './components/Layout';
import { NodeStatusBanner } from './components/Status/NodeStatusBanner';
import { BatchPage } from './routes/BatchPage';
import { HistoryPage } from './routes/HistoryPage';
import { HistoryDetailPage } from './routes/HistoryDetailPage';
import { SettingsPage } from './routes/SettingsPage';
import { CollectionListPage } from './routes/CollectionListPage';
import { RecentlyDeletedPage } from './routes/RecentlyDeletedPage';
import { RoiCalculatorPage } from './routes/RoiCalculatorPage';
import { QuickListingPage } from './routes/QuickListingPage';
import { PressingDirectoryPage } from './routes/PressingDirectoryPage';
import { UpgradePage } from './routes/UpgradePage';
import { CollectionInventoryPage } from './routes/CollectionInventoryPage';
import { CollectionWantlistPage } from './routes/CollectionWantlistPage';
import { DealerRoute } from './components/Auth/DealerRoute';
import { Toaster } from 'sonner';
import { resolvedTheme, THEME_CHANGED_EVENT } from './theme/theme';
import { refreshGradeScale } from './api/gradeScale';
import { AuthProvider } from './contexts/AuthContext';

import { AuthPage } from './routes/AuthPage';
import { ResetPasswordPage, VerifyEmailPage } from './routes/AccountLinkPages';
import { LegalPage } from './routes/LegalPage';
import { ProviderHandoffPage, ProviderReturnPage } from './routes/ProviderHandoffPage';
import { ReviewPage } from './routes/ReviewPage';
import { AnnotationTestPage } from './routes/AnnotationTestPage';
import { ProtectedRoute } from './components/Auth/ProtectedRoute';

import { JobDetailsPage } from './routes/JobDetailsPage';
import { LandingPage } from './routes/LandingPage';
import { AuditPage } from './routes/AuditPage';
import { CollectorUploadPage } from './routes/CollectorUploadPage';
import { CaptureQueuePage } from './routes/CaptureQueuePage';
import { CaptureAuditPage } from './routes/CaptureAuditPage';
import { ResultPage } from './routes/ResultPage';
import { CollectionDetailPage } from './routes/CollectionDetailPage';
import { BulkImportPage } from './routes/BulkImportPage';
import { ToolsDirectoryPage } from './routes/ToolsDirectoryPage';

function AppRoutes() {
    const location = useLocation();
    const isLandingPage = location.pathname === '/';

    const routes = (
        <Routes>
                    <Route path="/" element={<LandingPage />} />
                    <Route path="/scan" element={<ProtectedRoute><CollectorUploadPage /></ProtectedRoute>} />
                    <Route path="/scan/history" element={<ProtectedRoute><HistoryPage /></ProtectedRoute>} />
                    <Route path="/scan/guides" element={<ProtectedRoute><DealerRoute><ToolsDirectoryPage /></DealerRoute></ProtectedRoute>} />
                    <Route path="/auth" element={<AuthPage />} />
                    <Route path="/auth/verify-email" element={<VerifyEmailPage />} />
                    <Route path="/auth/reset-password" element={<ResetPasswordPage />} />
                    {/* Google/Apple hand-off for the phone apps and Apple's return address (M5b): open signed out. */}
                    <Route path="/auth/provider-handoff" element={<ProviderHandoffPage />} />
                    <Route path="/auth/provider-return" element={<ProviderReturnPage />} />
                    <Route path="/legal/:name" element={<LegalPage />} />
                    <Route path="/batch" element={<ProtectedRoute><DealerRoute><BatchPage /></DealerRoute></ProtectedRoute>} />
                    <Route path="/bulk-import" element={<ProtectedRoute><DealerRoute><BulkImportPage /></DealerRoute></ProtectedRoute>} />
                    <Route path="/history" element={<ProtectedRoute><HistoryPage /></ProtectedRoute>} />
                    <Route path="/history/:id" element={<ProtectedRoute><HistoryDetailPage /></ProtectedRoute>} />
                    {/* Prices are off for the alpha (M2.8): the collection opens on the list. The dashboard was a portfolio of
                        estimated values; its address is kept for old links and goes to the list too. */}
                    <Route path="/collection" element={<Navigate to="/collection/list" replace />} />
                    <Route path="/collection/dashboard" element={<Navigate to="/collection/list" replace />} />
                    <Route path="/collection/history" element={<ProtectedRoute><HistoryPage /></ProtectedRoute>} />
                    <Route path="/collection/list" element={<ProtectedRoute><CollectionListPage /></ProtectedRoute>} />
                    <Route path="/collection/deleted" element={<ProtectedRoute><RecentlyDeletedPage /></ProtectedRoute>} />
                    <Route path="/collection/:id" element={<ProtectedRoute><CollectionDetailPage /></ProtectedRoute>} />
                    <Route path="/review/:id" element={<ProtectedRoute><DealerRoute><ReviewPage /></DealerRoute></ProtectedRoute>} />
                    <Route path="/settings" element={<ProtectedRoute><SettingsPage /></ProtectedRoute>} />
                    {/* The ROI calculator and the pressing directory show figures the app made up: dealer accounts only (M2.8). */}
                    <Route path="/roi" element={<ProtectedRoute><DealerRoute><RoiCalculatorPage /></DealerRoute></ProtectedRoute>} />
                    {/* Not part of the alpha (M2.9): tool pages, the listing template and drafts, the payment page, a developer
                        test page and two old result pages. They sit behind the dealer switch, like the dealer pages. */}
                    <Route path="/tools" element={<ProtectedRoute><DealerRoute><ToolsDirectoryPage /></DealerRoute></ProtectedRoute>} />
                    <Route path="/listing" element={<ProtectedRoute><DealerRoute><QuickListingPage /></DealerRoute></ProtectedRoute>} />
                    <Route path="/pressing" element={<ProtectedRoute><DealerRoute><PressingDirectoryPage /></DealerRoute></ProtectedRoute>} />
                    <Route path="/inventory" element={<Navigate to="/collection/inventory" replace />} />
                    <Route path="/wantlist" element={<Navigate to="/collection/wantlist" replace />} />
                    <Route path="/collection/inventory" element={<ProtectedRoute><DealerRoute><CollectionInventoryPage /></DealerRoute></ProtectedRoute>} />
                    <Route path="/collection/wantlist" element={<ProtectedRoute><CollectionWantlistPage /></ProtectedRoute>} />
                    <Route path="/upgrade" element={<ProtectedRoute><DealerRoute><UpgradePage /></DealerRoute></ProtectedRoute>} />
                    <Route path="/test" element={<ProtectedRoute><DealerRoute><AnnotationTestPage /></DealerRoute></ProtectedRoute>} />
                    <Route path="/premium" element={<ProtectedRoute><CollectorUploadPage /></ProtectedRoute>} />
                    <Route path="/premium/job/:job_id" element={<ProtectedRoute><DealerRoute><JobDetailsPage /></DealerRoute></ProtectedRoute>} />
                    <Route path="/audit" element={<ProtectedRoute><DealerRoute><AuditPage /></DealerRoute></ProtectedRoute>} />
                    <Route path="/audit-queue" element={<ProtectedRoute><CaptureQueuePage /></ProtectedRoute>} />
                    <Route path="/audit-queue/:submissionId" element={<ProtectedRoute><CaptureAuditPage /></ProtectedRoute>} />
                    <Route path="/results/:submissionId" element={<ProtectedRoute><ResultPage /></ProtectedRoute>} />
        </Routes>
    );

    // The hand-off pages open in a phone app's browser tab: no app menu that would lead away from the sign-in.
    const isProviderPage = location.pathname === '/auth/provider-handoff' || location.pathname === '/auth/provider-return';
    if (isLandingPage || isProviderPage) return routes;

    return (
        <ProductLayout statusContent={<NodeStatusBanner />}>
            {routes}
        </ProductLayout>
    );
}

/** Snackbars are inverse to the page (DESIGN.md): a light toast on dark, a dark toast on light. */
function useToastTheme(): 'light' | 'dark' {
    const [theme, setTheme] = useState<'light' | 'dark'>(() => (resolvedTheme() === 'dark' ? 'light' : 'dark'));
    useEffect(() => {
        const update = () => setTheme(resolvedTheme() === 'dark' ? 'light' : 'dark');
        const media = typeof window.matchMedia === 'function' ? window.matchMedia('(prefers-color-scheme: light)') : null;
        window.addEventListener(THEME_CHANGED_EVENT, update);
        media?.addEventListener('change', update);
        update();
        return () => { window.removeEventListener(THEME_CHANGED_EVENT, update); media?.removeEventListener('change', update); };
    }, []);
    return theme;
}

function App() {
    const toastTheme = useToastTheme();
    // Served grade labels: fetched once per load, best effort (the cached copy shows until it arrives).
    useEffect(() => { void refreshGradeScale(); }, []);
    return (
        <AuthProvider>
            <BrowserRouter>
                <Toaster position="bottom-right" richColors theme={toastTheme} />
                <AppRoutes />
            </BrowserRouter>
        </AuthProvider>
    );
}

export default App;

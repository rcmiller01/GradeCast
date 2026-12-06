// Settings (alpha plan M2.9). An account sees its own things: who it is (with sign-out and deleting
// the account), the books it has left on GradeCast's key, its own model key (M2.10), its training
// choice, its email choice, an export of its collection, how the app looks, and where to get help
// (M2.11).
//
// The node's own panels sit behind the dealer switch (GET /account-settings/capabilities). Their
// routes are operator-only, so for anyone else they showed "unavailable", "Not found" or "offline".
import { useConfig } from '../hooks/useConfig';
import { useAccountCapabilities } from '../hooks/useAccountCapabilities';
import { PrivacyModeSelector } from '../components/Settings/PrivacyModeSelector';
import { PricingConfigForm } from '../components/Settings/PricingConfigForm';
import { PriceImport } from '../components/Settings/PriceImport';
import { CommunitySettings } from '../components/Settings/CommunitySettings';
import { CacheManagement } from '../components/Settings/CacheManagement';
import { RecoverySupportPanel } from '../components/Settings/RecoverySupportPanel';
import { OwnKeyCard } from '../components/Settings/OwnKeyCard';
import { AccountCard } from '../components/Settings/AccountCard';
import { BooksLeftCard } from '../components/Settings/BooksLeftCard';
import { TrainingChoiceCard } from '../components/Settings/TrainingChoiceCard';
import { ResultEmailCard } from '../components/Settings/ResultEmailCard';
import { ExportCard } from '../components/Settings/ExportCard';
import { AppearanceCard } from '../components/Settings/AppearanceCard';
import { HelpCard } from '../components/Settings/HelpCard';
import { ProblemReportsPanel } from '../components/Settings/ProblemReportsPanel';
import './CollectionWorkflow.css';

export function SettingsPage() {
    const { dealerImport } = useAccountCapabilities();
    return (
        <section className="settings-workbench">
            <div className="settings-status">YOUR ACCOUNT</div><h1>Settings</h1>
            <p>Your account, your books, what you share and how the app looks.</p>
            <div className="settings-grid">
                <AccountCard />
                <BooksLeftCard />
                <OwnKeyCard />
                <TrainingChoiceCard />
                <ResultEmailCard />
                <ExportCard />
                <AppearanceCard />
                <HelpCard />
                {dealerImport && <NodeWorkspace />}
            </div>
        </section>
    );
}

/** The node's own settings, for an account with the dealer switch on. Asked for only when drawn. */
function NodeWorkspace() {
    const { config, loading, error, updateConfig } = useConfig();
    return <>
        <section className="settings-card"><h2>Problem reports</h2>
            <ProblemReportsPanel />
        </section>
        <section className="settings-card"><h2>Privacy & community</h2>
            {loading && <p>Loading node settings…</p>}
            {error && <p role="alert">Node settings are unavailable.</p>}
            {config && <PrivacyModeSelector mode={config.mode} onChange={(mode) => updateConfig({ mode })} />}
            <CommunitySettings />
        </section>
        <section className="settings-card"><h2>Pricing reference</h2>
            {config ? <PricingConfigForm settings={config.pricing_settings} onChange={(pricing_settings) => updateConfig({ pricing_settings })} />
                : <p>Connect your node to edit pricing settings.</p>}
            <PriceImport />
        </section>
        <section className="settings-card"><h2>Recovery & support</h2>
            <RecoverySupportPanel />
        </section>
        <section className="settings-card"><h2>Local cache</h2>
            <CacheManagement />
        </section>
    </>;
}

import { useState } from 'react';
import { readThemePreference, saveThemePreference, type ThemePreference } from '../../theme/theme';

const OPTIONS: ReadonlyArray<{ value: ThemePreference; label: string }> = [
    { value: 'system', label: 'System' },
    { value: 'dark', label: 'Dark' },
    { value: 'light', label: 'Light' },
];

export function AppearanceCard() {
    const [preference, setPreference] = useState<ThemePreference>(readThemePreference);

    const choose = (next: ThemePreference) => {
        saveThemePreference(next);
        setPreference(next);
    };

    return (
        <section className="settings-card">
            <h2>Appearance</h2>
            <p>System follows your device. Dark or Light is remembered on this device only.</p>
            <div role="radiogroup" aria-label="Theme" style={{ display: 'flex', gap: 'var(--space-2)' }}>
                {OPTIONS.map((option) => (
                    <button
                        key={option.value}
                        type="button"
                        role="radio"
                        aria-checked={preference === option.value}
                        onClick={() => choose(option.value)}
                        style={{
                            minHeight: 36,
                            padding: '0 var(--space-4)',
                            borderRadius: 'var(--radius-md)',
                            border: `1px solid ${preference === option.value ? 'var(--accent-border)' : 'var(--border-strong)'}`,
                            background: preference === option.value ? 'var(--accent-subtle)' : 'var(--surface-raised)',
                            color: 'var(--text-primary)',
                            font: 'inherit',
                            cursor: 'pointer',
                        }}
                    >
                        {option.label}
                    </button>
                ))}
            </div>
        </section>
    );
}

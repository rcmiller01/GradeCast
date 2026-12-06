interface PrivacyModeSelectorProps {
    mode: string;
    onChange: (mode: string) => void;
}

export function PrivacyModeSelector({ mode, onChange }: PrivacyModeSelectorProps) {
    const modes = [
        { value: 'paranoid', label: 'Paranoid', desc: 'No outbound network calls.' },
        { value: 'anonymous', label: 'Anonymous', desc: 'Minimal telemetry (disabled in v0.1).' },
        { value: 'power', label: 'Power User', desc: 'Full features (disabled in v0.1).' },
    ];

    return (
        <div className="cg-components-settings-privacymodeselector-1" >
            <h3>Privacy Mode</h3>
            <div className="cg-components-settings-privacymodeselector-2" >
                {modes.map((m) => (
                    <label key={m.value} className="cg-components-settings-privacymodeselector-3" style={{ border: `2px solid ${mode === m.value ? 'var(--accent-teal)' : 'var(--color-surface-2)'}`, backgroundColor: mode === m.value ? 'color-mix(in srgb, var(--accent-teal) 12%, transparent)' : 'var(--color-surface)' }}>
                        <input
                            type="radio"
                            name="privacy_mode"
                            value={m.value}
                            checked={mode === m.value}
                            onChange={(e) => onChange(e.target.value)}
                            className="cg-components-settings-privacymodeselector-4"
                        />
                        <strong>{m.label}</strong>
                        <p className="cg-components-settings-privacymodeselector-5" >
                            {m.desc}
                        </p>
                    </label>
                ))}
            </div>
        </div>
    );
}

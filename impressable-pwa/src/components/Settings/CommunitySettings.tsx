import { useState } from 'react';
import { communityService } from '../../services/communityService';

export function CommunitySettings() {
    const [enabled, setEnabled] = useState(communityService.isOptedIn());

    const handleToggle = (checked: boolean) => {
        communityService.setOptIn(checked);
        setEnabled(checked);
    };

    return (
        <div className="cg-components-settings-communitysettings-1" >
            <h3 className="cg-components-settings-communitysettings-2" >
                Community & Data
            </h3>

            <div className="cg-components-settings-communitysettings-3" >
                <label className="cg-components-settings-communitysettings-4" >
                    <input
                        type="checkbox"
                        checked={enabled}
                        onChange={(e) => handleToggle(e.target.checked)}
                        className="cg-components-settings-communitysettings-5"
                    />
                    <span className="cg-components-settings-communitysettings-6" style={{ backgroundColor: enabled ? 'var(--color-success)' : 'var(--color-border-dark)' }}>
                        <span className="cg-components-settings-communitysettings-7" style={{ transform: enabled ? 'translateX(24px)' : 'translateX(0)' }} />
                    </span>
                </label>

                <div>
                    <div className="cg-components-settings-communitysettings-8" >
                        Help improve recommendations
                    </div>
                    <div className="cg-components-settings-communitysettings-9" >
                        Share anonymized press outcomes (before/after grades) to help the community learn which defects are pressable.
                        Your User ID is hashed and no personal data is shared.
                    </div>
                </div>
            </div>
        </div>
    );
}

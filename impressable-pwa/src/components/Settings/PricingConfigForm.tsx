import { PricingSettings } from '../../types/nodeTypes';

interface PricingConfigFormProps {
    settings: PricingSettings;
    onChange: (settings: PricingSettings) => void;
}

export function PricingConfigForm({ settings, onChange }: PricingConfigFormProps) {
    const handleChange = (field: keyof PricingSettings, value: string) => {
        onChange({
            ...settings,
            [field]: parseFloat(value) || 0,
        });
    };

    return (
        <div className="cg-components-settings-pricingconfigform-1" >
            <h3>Pricing & ROI</h3>
            <div className="cg-components-settings-pricingconfigform-2" >
                <label>
                    <div className="cg-components-settings-pricingconfigform-3" >
                        Press Cost ($)
                    </div>
                    <input
                        type="number"
                        step="0.01"
                        value={settings.press_cost}
                        onChange={(e) => handleChange('press_cost', e.target.value)}
                        className="cg-components-settings-pricingconfigform-4"
                    />
                </label>

                <label>
                    <div className="cg-components-settings-pricingconfigform-5" >
                        Grading Fee ($)
                    </div>
                    <input
                        type="number"
                        step="0.01"
                        value={settings.grading_fee}
                        onChange={(e) => handleChange('grading_fee', e.target.value)}
                        className="cg-components-settings-pricingconfigform-6"
                    />
                </label>

                <label>
                    <div className="cg-components-settings-pricingconfigform-7" >
                        Min ROI Threshold ($)
                    </div>
                    <input
                        type="number"
                        step="1"
                        value={settings.min_roi_threshold}
                        onChange={(e) => handleChange('min_roi_threshold', e.target.value)}
                        className="cg-components-settings-pricingconfigform-8"
                    />
                </label>
            </div>
        </div>
    );
}

/**
 * Quick Listing Tool
 *
 * eBay description generator for comics.
 * Phase 2.5: Revenue Foundation
 */

import { useState, useCallback } from 'react';
import { toast } from 'sonner';

interface ComicDetails {
    title: string;
    issueNumber: string;
    publisher: string;
    year: string;
    grade: string;
    variant: string;
    keyFeatures: string[];
    condition: string;
    defects: string[];
}

const GRADE_DESCRIPTIONS: Record<string, string> = {
    '10.0': 'Gem Mint - Perfect in every way',
    '9.9': 'Mint - Nearly perfect with only the slightest imperfections',
    '9.8': 'Near Mint/Mint - Nearly perfect with only minor imperfections',
    '9.6': 'Near Mint+ - Nearly perfect with a minor fault',
    '9.4': 'Near Mint - Almost perfect with minimal wear',
    '9.2': 'Near Mint- - Very minor wear, sharp corners',
    '9.0': 'Very Fine/Near Mint - Outstanding condition with very minor wear',
    '8.5': 'Very Fine+ - Above average preservation, minor wear',
    '8.0': 'Very Fine - Attractive copy with moderate wear',
    '7.5': 'Very Fine- - Above average with some visible wear',
    '7.0': 'Fine/Very Fine - Above average with moderate wear',
    '6.5': 'Fine+ - Slightly above average with moderate wear',
    '6.0': 'Fine - Average condition with moderate wear',
    '5.5': 'Fine- - Slightly below average condition',
    '5.0': 'Very Good/Fine - Below average with noticeable wear',
    '4.0': 'Very Good - Obvious wear but still complete',
    '3.0': 'Good/Very Good - Shows heavy wear',
    '2.0': 'Good - Well read with heavy wear',
    '1.0': 'Fair - Very heavy wear, still complete',
};

const KEY_FEATURE_OPTIONS = [
    '1st Appearance',
    '1st Cover Appearance',
    'Origin Story',
    'Death Issue',
    'Wedding Issue',
    'Variant Cover',
    'Newsstand Edition',
    'Direct Edition',
    'Canadian Price Variant',
    'UK Price Variant',
    'CGC Candidate',
    'Movie/TV Key',
    'Classic Cover',
    'Low Print Run',
];

const DEFECT_OPTIONS = [
    'Spine tick(s)',
    'Corner crease',
    'Light foxing',
    'Small tear',
    'Color break',
    'Subscription crease',
    'Minor staining',
    'Slight fading',
    'Bindery defect',
    'Manufacturing defect',
];

export function QuickListingPage() {
    const [details, setDetails] = useState<ComicDetails>({
        title: '',
        issueNumber: '',
        publisher: 'Marvel Comics',
        year: '',
        grade: '9.4',
        variant: '',
        keyFeatures: [],
        condition: '',
        defects: [],
    });

    const [generatedListing, setGeneratedListing] = useState<string>('');
    const [listingFormat, setListingFormat] = useState<'ebay' | 'simple'>('ebay');

    const updateField = <K extends keyof ComicDetails>(field: K, value: ComicDetails[K]) => {
        setDetails(prev => ({ ...prev, [field]: value }));
    };

    const toggleKeyFeature = (feature: string) => {
        setDetails(prev => ({
            ...prev,
            keyFeatures: prev.keyFeatures.includes(feature)
                ? prev.keyFeatures.filter(f => f !== feature)
                : [...prev.keyFeatures, feature]
        }));
    };

    const toggleDefect = (defect: string) => {
        setDetails(prev => ({
            ...prev,
            defects: prev.defects.includes(defect)
                ? prev.defects.filter(d => d !== defect)
                : [...prev.defects, defect]
        }));
    };

    const generateListing = useCallback(() => {
        const { title, issueNumber, publisher, year, grade, variant, keyFeatures, condition, defects } = details;

        if (!title || !issueNumber) {
            toast.error('Please enter title and issue number');
            return;
        }

        const gradeDesc = GRADE_DESCRIPTIONS[grade] || 'Excellent condition';

        let listing = '';

        if (listingFormat === 'ebay') {
            // eBay HTML format
            listing = `<div style="font-family: Arial, sans-serif; max-width: 800px; margin: 0 auto;">
<h1 style="color: var(--color-border-dark); border-bottom: 2px solid var(--accent-blue); padding-bottom: 10px;">
${title} #${issueNumber}${variant ? ` - ${variant}` : ''} (${publisher}, ${year}) - ${grade}
</h1>

<div style="background: var(--color-text); padding: 15px; border-radius: 5px; margin: 15px 0;">
<h2 style="color: var(--accent-blue); margin-top: 0;">Comic Details</h2>
<table style="width: 100%; border-collapse: collapse;">
<tr><td style="padding: 5px 0; font-weight: bold; width: 150px;">Title:</td><td>${title}</td></tr>
<tr><td style="padding: 5px 0; font-weight: bold;">Issue:</td><td>#${issueNumber}</td></tr>
<tr><td style="padding: 5px 0; font-weight: bold;">Publisher:</td><td>${publisher}</td></tr>
<tr><td style="padding: 5px 0; font-weight: bold;">Year:</td><td>${year}</td></tr>
<tr><td style="padding: 5px 0; font-weight: bold;">Grade:</td><td><strong>${grade}</strong> - ${gradeDesc}</td></tr>
${variant ? `<tr><td style="padding: 5px 0; font-weight: bold;">Variant:</td><td>${variant}</td></tr>` : ''}
</table>
</div>

${keyFeatures.length > 0 ? `
<div style="background: var(--accent-yellow); padding: 15px; border-radius: 5px; margin: 15px 0; border-left: 4px solid var(--accent-yellow);">
<h2 style="color: var(--accent-yellow); margin-top: 0;">Key Features</h2>
<ul style="margin: 0; padding-left: 20px;">
${keyFeatures.map(f => `<li style="padding: 3px 0;">${f}</li>`).join('\n')}
</ul>
</div>
` : ''}

<div style="background: var(--accent-blue); padding: 15px; border-radius: 5px; margin: 15px 0;">
<h2 style="color: var(--accent-blue); margin-top: 0;">Condition Notes</h2>
<p style="margin: 0;">${condition || `This comic is in ${gradeDesc.toLowerCase()} and has been stored in a bag and board.`}</p>
${defects.length > 0 ? `
<p style="margin-top: 10px;"><strong>Noted defects:</strong></p>
<ul style="margin: 5px 0; padding-left: 20px;">
${defects.map(d => `<li>${d}</li>`).join('\n')}
</ul>
` : ''}
</div>

<div style="background: var(--color-success); padding: 15px; border-radius: 5px; margin: 15px 0; border-left: 4px solid var(--color-success);">
<h2 style="color: var(--color-success); margin-top: 0;">Shipping & Handling</h2>
<ul style="margin: 0; padding-left: 20px;">
<li>Comic will be shipped in a Gemini mailer with cardboard backing</li>
<li>Bagged and boarded for protection</li>
<li>Tracking number provided</li>
<li>Ships within 1-2 business days of payment</li>
</ul>
</div>

<div style="background: var(--color-danger); padding: 15px; border-radius: 5px; margin: 15px 0;">
<h2 style="color: var(--color-danger); margin-top: 0;">Terms</h2>
<ul style="margin: 0; padding-left: 20px;">
<li>All sales are final</li>
<li>Grading is subjective - please review photos carefully</li>
<li>Combined shipping available for multiple purchases</li>
<li>Payment due within 3 days of auction end</li>
</ul>
</div>

<p style="text-align: center; color: var(--color-text-muted); font-size: 12px; margin-top: 20px;">
Graded with GradeCast | Questions? Message us!
</p>
</div>`;
        } else {
            // Simple text format
            listing = `${title} #${issueNumber}${variant ? ` - ${variant}` : ''} (${publisher}, ${year})
Grade: ${grade} - ${gradeDesc}

${keyFeatures.length > 0 ? `KEY FEATURES:\n${keyFeatures.map(f => `- ${f}`).join('\n')}\n\n` : ''}CONDITION:
${condition || `This comic is in ${gradeDesc.toLowerCase()} and has been stored in a bag and board.`}
${defects.length > 0 ? `\nNoted defects: ${defects.join(', ')}` : ''}

SHIPPING:
- Shipped in a Gemini mailer with cardboard backing
- Bagged and boarded for protection
- Tracking number provided
- Ships within 1-2 business days

TERMS:
- All sales are final
- Grading is subjective - please review photos carefully
- Combined shipping available

Graded with GradeCast`;
        }

        setGeneratedListing(listing);
        toast.success('Listing generated!');
    }, [details, listingFormat]);

    const copyToClipboard = useCallback(() => {
        navigator.clipboard.writeText(generatedListing);
        toast.success('Copied to clipboard!');
    }, [generatedListing]);

    return (
        <div className="cg-routes-quicklistingpage-1" >
            <div className="cg-routes-quicklistingpage-2" >
                <h1 className="cg-routes-quicklistingpage-3" >Quick Listing Tool</h1>
                <p className="cg-routes-quicklistingpage-4" >
                    Generate professional eBay listings for your comics in seconds.
                </p>
            </div>

            <div className="cg-routes-quicklistingpage-5" >
                {/* Input Panel */}
                <div className="cg-routes-quicklistingpage-6" >
                    <h2 className="cg-routes-quicklistingpage-7" >
                        Comic Details
                    </h2>

                    <div className="cg-routes-quicklistingpage-8" >
                        <div>
                            <label className="cg-routes-quicklistingpage-9" >
                                Title *
                            </label>
                            <input
                                type="text"
                                value={details.title}
                                onChange={(e) => updateField('title', e.target.value)}
                                placeholder="e.g., Amazing Spider-Man"
                                className="cg-routes-quicklistingpage-10"
                            />
                        </div>
                        <div>
                            <label className="cg-routes-quicklistingpage-11" >
                                Issue # *
                            </label>
                            <input
                                type="text"
                                value={details.issueNumber}
                                onChange={(e) => updateField('issueNumber', e.target.value)}
                                placeholder="e.g., 300"
                                className="cg-routes-quicklistingpage-12"
                            />
                        </div>
                    </div>

                    <div className="cg-routes-quicklistingpage-13" >
                        <div>
                            <label className="cg-routes-quicklistingpage-14" >
                                Publisher
                            </label>
                            <select
                                value={details.publisher}
                                onChange={(e) => updateField('publisher', e.target.value)}
                                className="cg-routes-quicklistingpage-15"
                            >
                                <option>Marvel Comics</option>
                                <option>DC Comics</option>
                                <option>Image Comics</option>
                                <option>Dark Horse Comics</option>
                                <option>IDW Publishing</option>
                                <option>Valiant Comics</option>
                                <option>Boom! Studios</option>
                                <option>Other</option>
                            </select>
                        </div>
                        <div>
                            <label className="cg-routes-quicklistingpage-16" >
                                Year
                            </label>
                            <input
                                type="text"
                                value={details.year}
                                onChange={(e) => updateField('year', e.target.value)}
                                placeholder="e.g., 1988"
                                className="cg-routes-quicklistingpage-17"
                            />
                        </div>
                    </div>

                    <div className="cg-routes-quicklistingpage-18" >
                        <div>
                            <label className="cg-routes-quicklistingpage-19" >
                                Grade
                            </label>
                            <select
                                value={details.grade}
                                onChange={(e) => updateField('grade', e.target.value)}
                                className="cg-routes-quicklistingpage-20"
                            >
                                {Object.keys(GRADE_DESCRIPTIONS).map(g => (
                                    <option key={g} value={g}>{g}</option>
                                ))}
                            </select>
                        </div>
                        <div>
                            <label className="cg-routes-quicklistingpage-21" >
                                Variant (optional)
                            </label>
                            <input
                                type="text"
                                value={details.variant}
                                onChange={(e) => updateField('variant', e.target.value)}
                                placeholder="e.g., Newsstand"
                                className="cg-routes-quicklistingpage-22"
                            />
                        </div>
                    </div>

                    <div className="cg-routes-quicklistingpage-23" >
                        <label className="cg-routes-quicklistingpage-24" >
                            Key Features
                        </label>
                        <div className="cg-routes-quicklistingpage-25" >
                            {KEY_FEATURE_OPTIONS.map(feature => (
                                <button
                                    key={feature}
                                    onClick={() => toggleKeyFeature(feature)}
                                    className="cg-routes-quicklistingpage-26" style={{ backgroundColor: details.keyFeatures.includes(feature) ? 'var(--accent-teal)' : 'var(--color-surface-2)', color: details.keyFeatures.includes(feature) ? 'var(--accent-teal-on)' : 'var(--color-text-secondary)' }}
                                >
                                    {feature}
                                </button>
                            ))}
                        </div>
                    </div>

                    <div className="cg-routes-quicklistingpage-27" >
                        <label className="cg-routes-quicklistingpage-28" >
                            Defects (if any)
                        </label>
                        <div className="cg-routes-quicklistingpage-29" >
                            {DEFECT_OPTIONS.map(defect => (
                                <button
                                    key={defect}
                                    onClick={() => toggleDefect(defect)}
                                    className="cg-routes-quicklistingpage-30" style={{ backgroundColor: details.defects.includes(defect) ? 'var(--color-danger)' : 'var(--color-surface-2)', color: details.defects.includes(defect) ? 'var(--color-bg-deep)' : 'var(--color-text-secondary)' }}
                                >
                                    {defect}
                                </button>
                            ))}
                        </div>
                    </div>

                    <div className="cg-routes-quicklistingpage-31" >
                        <label className="cg-routes-quicklistingpage-32" >
                            Additional Condition Notes
                        </label>
                        <textarea
                            value={details.condition}
                            onChange={(e) => updateField('condition', e.target.value)}
                            placeholder="Any additional notes about the comic's condition..."
                            rows={3}
                            className="cg-routes-quicklistingpage-33"
                        />
                    </div>

                    <div className="cg-routes-quicklistingpage-34" >
                        <label className="cg-routes-quicklistingpage-35" >
                            <input
                                type="radio"
                                checked={listingFormat === 'ebay'}
                                onChange={() => setListingFormat('ebay')}
                            />
                            <span className="cg-routes-quicklistingpage-36" >eBay HTML</span>
                        </label>
                        <label className="cg-routes-quicklistingpage-37" >
                            <input
                                type="radio"
                                checked={listingFormat === 'simple'}
                                onChange={() => setListingFormat('simple')}
                            />
                            <span className="cg-routes-quicklistingpage-38" >Plain Text</span>
                        </label>
                    </div>

                    <button
                        onClick={generateListing}
                        className="cg-routes-quicklistingpage-39"
                    >
                        Generate Listing
                    </button>
                </div>

                {/* Output Panel */}
                <div className="cg-routes-quicklistingpage-40" >
                    <div className="cg-routes-quicklistingpage-41" >
                        <h2 className="cg-routes-quicklistingpage-42" >
                            Generated Listing
                        </h2>
                        {generatedListing && (
                            <button
                                onClick={copyToClipboard}
                                className="cg-routes-quicklistingpage-43"
                            >
                                Copy to Clipboard
                            </button>
                        )}
                    </div>

                    {generatedListing ? (
                        <>
                            {listingFormat === 'ebay' ? (
                                <div
                                    className="cg-routes-quicklistingpage-44"
                                    dangerouslySetInnerHTML={{ __html: generatedListing }}
                                />
                            ) : (
                                <pre className="cg-routes-quicklistingpage-45" >
                                    {generatedListing}
                                </pre>
                            )}

                            <div className="cg-routes-quicklistingpage-46" >
                                <h3 className="cg-routes-quicklistingpage-47" >
                                    Raw {listingFormat === 'ebay' ? 'HTML' : 'Text'}
                                </h3>
                                <textarea
                                    value={generatedListing}
                                    readOnly
                                    rows={6}
                                    className="cg-routes-quicklistingpage-48"
                                />
                            </div>
                        </>
                    ) : (
                        <div className="cg-routes-quicklistingpage-49" >
                            <div className="cg-routes-quicklistingpage-50" >📝</div>
                            <p>Fill in the details and click "Generate Listing" to create your eBay description.</p>
                        </div>
                    )}
                </div>
            </div>

            {/* Pro Feature Notice */}
            <div className="cg-routes-quicklistingpage-51" >
                <span className="cg-routes-quicklistingpage-52" >PRO</span>
                <span className="cg-routes-quicklistingpage-53" >
                    Unlock auto-fill from your collection, custom templates, and batch listing export with
                </span>
                <strong className="cg-routes-quicklistingpage-54" > GradeCast Pro</strong>
                <span className="cg-routes-quicklistingpage-55" > — $9.99/month</span>
            </div>
        </div>
    );
}

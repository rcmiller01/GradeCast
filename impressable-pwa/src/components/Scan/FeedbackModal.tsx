import { useState } from 'react';
import { communityService } from '../../services/communityService';
import { Defect } from '../../types/nodeTypes';
import { toast } from 'sonner';

interface FeedbackModalProps {
    isOpen: boolean;
    onClose: () => void;
    defects: Defect[];
    currentGrade: string;
    potentialGrade: string;
}

export function FeedbackModal({ isOpen, onClose, defects, currentGrade, potentialGrade }: FeedbackModalProps) {
    const [outcome, setOutcome] = useState<'improved' | 'same' | 'worse' | null>(null);
    const [isSubmitting, setIsSubmitting] = useState(false);

    if (!isOpen) return null;

    const handleSubmit = async () => {
        if (!outcome) return;

        setIsSubmitting(true);
        try {
            // Submit a result for each pressable defect
            const pressableDefects = defects.filter(d => d.pressability !== 'none' && d.pressability !== 'unknown');

            if (pressableDefects.length === 0) {
                // If no specific pressable defects, maybe submit for all?
                // Or just warn? For MVP, let's submit for all defects if outcome is improved.
            }

            const promises = pressableDefects.map(defect => {
                return communityService.submitResult({
                    defect_type: defect.type,
                    before_grade: parseFloat(currentGrade),
                    after_grade: outcome === 'improved' ? parseFloat(potentialGrade) : parseFloat(currentGrade), // Simplified logic
                    press_outcome: outcome
                });
            });

            await Promise.all(promises);
            toast.success('Thanks for sharing your results!');
            onClose();
        } catch (error) {
            console.error('Failed to submit feedback:', error);
            toast.error('Failed to submit feedback');
        } finally {
            setIsSubmitting(false);
        }
    };

    return (
        <div className="cg-components-scan-feedbackmodal-1" >
            <div className="cg-components-scan-feedbackmodal-2" >
                <h3 className="cg-components-scan-feedbackmodal-3" >Did you press this book?</h3>
                <p className="cg-components-scan-feedbackmodal-4" >
                    Help the community by sharing the outcome. Your data is anonymized.
                </p>

                <div className="cg-components-scan-feedbackmodal-5" >
                    <button
                        onClick={() => setOutcome('improved')}
                        className="cg-components-scan-feedbackmodal-6" style={{ borderColor: outcome === 'improved' ? 'var(--color-success)' : 'var(--color-border)', backgroundColor: outcome === 'improved' ? 'var(--color-success-light)' : 'var(--color-surface)' }}
                    >
                        <div className="cg-components-scan-feedbackmodal-7" >Improved</div>
                        <div className="cg-components-scan-feedbackmodal-8" >Grade went up</div>
                    </button>
                    <button
                        onClick={() => setOutcome('same')}
                        className="cg-components-scan-feedbackmodal-9" style={{ borderColor: outcome === 'same' ? 'var(--accent-yellow)' : 'var(--color-border)', backgroundColor: outcome === 'same' ? 'var(--color-warning-light)' : 'var(--color-surface)' }}
                    >
                        <div className="cg-components-scan-feedbackmodal-10" >No Change</div>
                        <div className="cg-components-scan-feedbackmodal-11" >Grade stayed same</div>
                    </button>
                    <button
                        onClick={() => setOutcome('worse')}
                        className="cg-components-scan-feedbackmodal-12" style={{ borderColor: outcome === 'worse' ? 'var(--color-danger)' : 'var(--color-border)', backgroundColor: outcome === 'worse' ? 'var(--color-error-light)' : 'var(--color-surface)' }}
                    >
                        <div className="cg-components-scan-feedbackmodal-13" >Worse</div>
                        <div className="cg-components-scan-feedbackmodal-14" >Grade went down</div>
                    </button>
                </div>

                <div className="cg-components-scan-feedbackmodal-15" >
                    <button
                        onClick={onClose}
                        className="cg-components-scan-feedbackmodal-16"
                    >
                        Cancel
                    </button>
                    <button
                        onClick={handleSubmit}
                        disabled={!outcome || isSubmitting}
                        className="cg-components-scan-feedbackmodal-17" style={{ cursor: !outcome || isSubmitting ? 'not-allowed' : 'pointer', opacity: !outcome || isSubmitting ? 0.7 : 1 }}
                    >
                        {isSubmitting ? 'Submitting...' : 'Submit Feedback'}
                    </button>
                </div>
            </div>
        </div>
    );
}

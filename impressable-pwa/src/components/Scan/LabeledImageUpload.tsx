import { ImageUpload } from './ImageUpload';
import type { ImageSelectionContext } from '../../types/uploadQuality';

interface LabeledImageUploadProps {
    label: string;
    description: string;
    required?: boolean;
    onImageSelected: (base64: string, file: File, context?: ImageSelectionContext) => void;
    disabled?: boolean;
    imageSrc?: string | null;
    onReupload?: () => void;
    qualityMode?: 'advisory' | 'premium';
}

export function LabeledImageUpload({
    label,
    description,
    required = false,
    onImageSelected,
    disabled = false,
    imageSrc,
    onReupload,
    qualityMode = 'advisory',
}: LabeledImageUploadProps) {
    return (
        <div className="cg-components-scan-labeledimageupload-1" >
            {/* Header */}
            <div className="cg-components-scan-labeledimageupload-2" >
                <h4 className="cg-components-scan-labeledimageupload-3" >
                    {label}
                    {required && (
                        <span className="cg-components-scan-labeledimageupload-4" >
                            Required
                        </span>
                    )}
                </h4>
                <p className="cg-components-scan-labeledimageupload-5" >
                    {description}
                </p>
            </div>

            {/* Upload zone or thumbnail */}
            {imageSrc ? (
                <div className="cg-components-scan-labeledimageupload-6" >
                    <img
                        src={imageSrc}
                        alt={label}
                        className="cg-components-scan-labeledimageupload-7"
                    />
                    <button
                        onClick={onReupload}
                        className="cg-components-scan-labeledimageupload-8"
                    >
                        Re-upload
                    </button>
                </div>
            ) : (
                <ImageUpload
                    onImageSelected={onImageSelected}
                    disabled={disabled}
                    qualityMode={qualityMode}
                />
            )}
        </div>
    );
}

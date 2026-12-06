import { ComicSearchTypeahead } from '../ComicID/ComicSearchTypeahead';
import type { CandidateItem } from '../../types/comicId';

interface ComicIdentityInputProps {
    title: string;
    issueNumber: string;
    onTitleChange: (title: string) => void;
    onIssueNumberChange: (issueNumber: string) => void;
    /** Called when the user selects a confirmed catalog entry from disambiguation */
    onComicSelected?: (catalogId: string, item: CandidateItem) => void;
    /** SHA-256 of a pre-captured front cover for enrichment */
    imageSha256?: string;
    /** S3 key of a pre-uploaded front cover for enrichment */
    imageS3Key?: string;
    disabled?: boolean;
}

export function ComicIdentityInput({
    title,
    issueNumber,
    onTitleChange,
    onIssueNumberChange,
    onComicSelected,
    imageSha256,
    imageS3Key,
    disabled = false,
}: ComicIdentityInputProps) {
    return (
        <ComicSearchTypeahead
            title={title}
            issueNumber={issueNumber}
            onTitleChange={onTitleChange}
            onIssueNumberChange={onIssueNumberChange}
            onComicSelected={onComicSelected}
            imageSha256={imageSha256}
            imageS3Key={imageS3Key}
            disabled={disabled}
        />
    );
}

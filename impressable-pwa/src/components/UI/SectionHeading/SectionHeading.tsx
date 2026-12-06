import type { HTMLAttributes } from 'react';
import '../ComicKit.css';

export interface SectionHeadingProps extends HTMLAttributes<HTMLDivElement> { title: string; overline?: string; description?: string; as?: 'h1' | 'h2' | 'h3'; }

export default function SectionHeading({ title, overline, description, as: Heading = 'h2', className = '', ...props }: SectionHeadingProps) {
  return <div className={`section-heading ${className}`} {...props}>
    {overline && <span className="section-heading__overline">{overline}</span>}
    <Heading className="section-heading__title">{title}</Heading>
    {description && <p className="section-heading__description">{description}</p>}
  </div>;
}

import React from 'react';
import './Badge.css';
import { gradeInfo } from '../../../utils/gradeBands';
import { useGradeScale } from '../../../api/gradeScale';

export interface BadgeProps {
  children: React.ReactNode;
  variant?: 'default' | 'primary' | 'success' | 'warning' | 'error' | 'info';
  size?: 'sm' | 'md' | 'lg';
  rounded?: boolean;
  dot?: boolean;
  className?: string;
}

const Badge: React.FC<BadgeProps> = ({
  children,
  variant = 'default',
  size = 'md',
  rounded = false,
  dot = false,
  className = '',
}) => {
  const classNames = [
    'badge',
    `badge-${variant}`,
    `badge-${size}`,
    rounded ? 'badge-rounded' : '',
    dot ? 'badge-dot' : '',
    className,
  ]
    .filter(Boolean)
    .join(' ');

  return (
    <span className={classNames}>
      {dot && <span className="badge-dot-indicator" />}
      {children}
    </span>
  );
};

export default Badge;

// Grade Badge Component
export interface GradeBadgeProps {
  grade: number;
  size?: 'sm' | 'md' | 'lg';
  showLabel?: boolean;
  certified?: boolean;
  className?: string;
}

export const GradeBadge: React.FC<GradeBadgeProps> = ({
  grade,
  size = 'md',
  showLabel = true,
  certified = false,
  className = '',
}) => {
  // The full name comes from the node's served scale; without it only the number prints.
  const scale = useGradeScale();
  const fullLabel = scale?.labelFor(grade)?.label;
  const classNames = [
    'grade-badge',
    `grade-badge-${size}`,
    certified ? 'grade-certified' : '',
    className,
  ]
    .filter(Boolean)
    .join(' ');

  return (
    <span className={classNames} data-band={gradeInfo(grade).band}>
      {certified && <span className="grade-cert-icon">✓</span>}
      <span className="grade-value">{grade.toFixed(1)}</span>
      {showLabel && fullLabel && <span className="grade-label">{fullLabel}</span>}
    </span>
  );
};

// Severity Badge Component
export interface SeverityBadgeProps {
  severity: 'minor' | 'moderate' | 'major' | 'severe';
  size?: 'sm' | 'md';
  className?: string;
}

export const SeverityBadge: React.FC<SeverityBadgeProps> = ({
  severity,
  size = 'sm',
  className = '',
}) => {
  const labels: Record<string, string> = {
    minor: 'Minor',
    moderate: 'Moderate',
    major: 'Major',
    severe: 'Severe',
  };

  const classNames = [
    'severity-badge',
    `severity-${severity}`,
    `severity-badge-${size}`,
    className,
  ]
    .filter(Boolean)
    .join(' ');

  return <span className={classNames}>{labels[severity]}</span>;
};
